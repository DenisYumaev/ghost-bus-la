"""The mailers (ADR-018, ADR-032). Offline: the Resend adapter talks to a mock transport, so no
test can reach the provider (hard rule 10)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ghostbus_api import mail, main
from ghostbus_api.mail import (
    FileMailer,
    MailPermanentError,
    MailQuotaError,
    MailTemporaryError,
    Message,
    ResendMailer,
)
from ghostbus_api.settings import Settings, from_env
from hypothesis import given
from hypothesis import strategies as st

KEY = "not-a-real-key"  # the mock transport never checks it
SENDER = "LA Bus Reliability <signin@mail.example.org>"
LINK = "https://example.org/auth/verify#token=s3cr3t-token"
MESSAGE = Message(to="rider@example.org", subject="Your sign-in link", text=f"Open {LINK}")


class Provider:
    """Stands in for api.resend.com: records each request and answers from a script."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(message_id: str = "49a3999c-0ce1-4ea6-ab68-afcd6dc2e794") -> httpx.Response:
    return httpx.Response(200, json={"id": message_id})


def refusal(status: int, name: str, message: str = "said the provider") -> httpx.Response:
    return httpx.Response(status, json={"statusCode": status, "name": name, "message": message})


def mailer(provider: Provider) -> ResendMailer:
    return ResendMailer(KEY, SENDER, transport=httpx.MockTransport(provider))


def body(request: httpx.Request) -> dict[str, Any]:
    decoded: dict[str, Any] = json.loads(request.content)
    return decoded


def test_a_send_is_one_authenticated_json_post_and_returns_the_providers_id() -> None:
    provider = Provider(ok("abc-123"))

    assert mailer(provider).send(MESSAGE) == "abc-123"

    (request,) = provider.requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.resend.com/emails"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    # Resend answers 403 to a request with no User-Agent (its API introduction).
    assert request.headers["user-agent"] == mail.USER_AGENT
    assert body(request) == {
        "from": SENDER,
        "to": ["rider@example.org"],
        "subject": "Your sign-in link",
        "text": f"Open {LINK}",
    }


def test_a_sign_in_link_carries_no_idempotency_key() -> None:
    provider = Provider(ok())
    mailer(provider).send(MESSAGE)
    assert "idempotency-key" not in provider.requests[0].headers


def test_an_alert_sends_its_key_and_its_html_part() -> None:
    provider = Provider(ok())
    alert = Message(
        to="rider@example.org",
        subject="Line 754 at 7:42 is canceled",
        text="plain",
        html="<p>rich</p>",
        idempotency_key="alert:42:cancel",
    )

    mailer(provider).send(alert)

    request = provider.requests[0]
    assert request.headers["idempotency-key"] == "alert:42:cancel"
    assert body(request)["html"] == "<p>rich</p>"
    assert body(request)["text"] == "plain"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.ConnectTimeout("timed out"), MailTemporaryError),
        (httpx.ReadTimeout("timed out"), MailTemporaryError),
        (httpx.ConnectError("no route"), MailTemporaryError),
        (refusal(500, "application_error"), MailTemporaryError),
        (refusal(503, "service_unavailable"), MailTemporaryError),
        (refusal(429, "rate_limit_exceeded"), MailTemporaryError),
        # Another request with this key is still running: safe to retry later (ADR-032, 5).
        (refusal(409, "concurrent_idempotent_requests"), MailTemporaryError),
        (refusal(429, "daily_quota_exceeded"), MailQuotaError),
        (refusal(429, "monthly_quota_exceeded"), MailQuotaError),
        # The same key with a different body: a bug on our side, never retried (ADR-032, 5).
        (refusal(409, "invalid_idempotent_request"), MailPermanentError),
        (refusal(422, "validation_error"), MailPermanentError),
        (refusal(400, "invalid_idempotency_key"), MailPermanentError),
        (refusal(401, "missing_api_key"), MailPermanentError),
        (refusal(403, "invalid_api_key"), MailPermanentError),
        # Not JSON at all (a proxy's error page): by status alone.
        (httpx.Response(502, text="<html>bad gateway</html>"), MailTemporaryError),
        (httpx.Response(404, text="not found"), MailPermanentError),
        # Anything that isn't an httpx error still arrives as a MailError.
        (RuntimeError("client has been closed"), MailPermanentError),
    ],
)
def test_each_failure_is_sorted_into_retry_or_give_up(
    answer: httpx.Response | Exception, expected: type[Exception]
) -> None:
    with pytest.raises(expected) as raised:
        mailer(Provider(answer)).send(MESSAGE)
    # Exactly the expected class for the two that the caller treats specially.
    if expected is MailTemporaryError:
        assert not isinstance(raised.value, MailQuotaError)


def test_a_quota_refusal_is_still_a_temporary_failure_for_the_retry_schedule() -> None:
    # ADR-032 decision 6: "a send failure like any other", plus an ops alert.
    assert issubclass(MailQuotaError, MailTemporaryError)


def test_one_send_is_one_request_the_caller_owns_retries() -> None:
    provider = Provider(refusal(500, "application_error"), ok())
    with pytest.raises(MailTemporaryError):
        mailer(provider).send(MESSAGE)
    assert len(provider.requests) == 1


def test_an_error_names_the_status_and_the_providers_code_and_nothing_personal() -> None:
    # A provider's message can quote the recipient, and the email's text holds a working link
    # (ADR-018 decision 6). Neither may reach a log through the exception.
    provider = Provider(refusal(422, "validation_error", "Invalid `to`: rider@example.org"))

    with pytest.raises(MailPermanentError) as raised:
        mailer(provider).send(MESSAGE)

    shown = f"{raised.value} {raised.value!r}"
    assert "422" in shown
    assert "validation_error" in shown
    assert "rider@example.org" not in shown
    assert "s3cr3t-token" not in shown
    assert KEY not in shown
    assert raised.value.status == 422
    assert raised.value.code == "validation_error"


def test_a_network_error_keeps_only_its_class() -> None:
    provider = Provider(httpx.ConnectError(f"cannot reach host for rider@example.org {KEY}"))
    with pytest.raises(MailTemporaryError) as raised:
        mailer(provider).send(MESSAGE)
    shown = f"{raised.value} {raised.value!r}"
    # The httpx error holds the request (address, link, key): it must not stay attached.
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert "ConnectError" in shown
    assert "rider@example.org" not in shown
    assert KEY not in shown


@pytest.mark.parametrize(
    "answer", [httpx.Response(200, json={"unexpected": True}), httpx.Response(202, text="ok")]
)
def test_a_success_without_an_id_still_counts_as_sent(answer: httpx.Response) -> None:
    # The provider accepted it. Reporting a failure would withdraw a link that is on its way.
    assert mailer(Provider(answer)).send(MESSAGE) == mail.UNKNOWN_ID


@pytest.mark.parametrize("key", ["", "k" * 257, "clé"])
def test_a_key_the_provider_would_refuse_never_leaves(key: str) -> None:
    provider = Provider(ok())
    with pytest.raises(MailPermanentError) as raised:
        mailer(provider).send(
            Message(to="a@example.org", subject="s", text="t", idempotency_key=key)
        )
    assert raised.value.code == "invalid_idempotency_key"
    assert provider.requests == []


def test_the_longest_allowed_key_is_sent() -> None:
    provider = Provider(ok())
    mailer(provider).send(
        Message(to="a@example.org", subject="s", text="t", idempotency_key="k" * 256)
    )
    assert len(provider.requests) == 1


def test_each_phase_of_a_request_is_bounded() -> None:
    assert mail.TIMEOUT.connect == 5.0
    assert mail.TIMEOUT.read == mail.TIMEOUT.write == mail.TIMEOUT.pool == 10.0


def test_the_key_and_the_message_body_stay_out_of_reprs() -> None:
    assert KEY not in repr(mailer(Provider()))
    alert = Message(to="a@example.org", subject="s", text="secret text", html="<p>secret html</p>")
    assert "secret" not in repr(alert)


@given(code=st.text(max_size=300), message=st.text(max_size=300))
def test_whatever_the_provider_says_the_error_is_short_and_plain(code: str, message: str) -> None:
    answer = httpx.Response(418, json={"name": code, "message": message})
    with pytest.raises(MailPermanentError) as raised:
        mailer(Provider(answer)).send(MESSAGE)
    assert len(str(raised.value)) < 120
    assert raised.value.code.isascii()
    assert all(c.isalnum() or c == "_" for c in raised.value.code)


@given(status=st.integers(min_value=300, max_value=599))
def test_every_refusal_raises_one_of_the_two_kinds(status: int) -> None:
    with pytest.raises((MailTemporaryError, MailPermanentError)) as raised:
        mailer(Provider(httpx.Response(status, json={"name": "x"}))).send(MESSAGE)
    retry = status in (408, 409, 429) or status >= 500
    assert isinstance(raised.value, MailTemporaryError) == retry


def test_the_file_mailer_returns_an_id_and_keeps_every_field(tmp_path: Path) -> None:
    file_mailer = FileMailer(tmp_path)
    alert = Message(to="a@example.org", subject="s", text="t", html="<p>t</p>", idempotency_key="k")

    first, second = file_mailer.send(alert), file_mailer.send(MESSAGE)

    assert first
    assert second
    assert first != second
    lines = (tmp_path / "messages.jsonl").read_text().splitlines()
    assert json.loads(lines[0]) == {
        "to": "a@example.org", "subject": "s", "text": "t", "html": "<p>t</p>",
        "idempotency_key": "k",
    }  # fmt: skip
    assert json.loads(lines[1])["html"] is None


# Which mailer the environment selects.


def settings(**overrides: Any) -> Settings:
    return Settings(database_url="postgresql+psycopg://u@localhost/x", **overrides)


def test_no_mail_settings_means_no_mailer() -> None:
    assert main.build_mailer(settings()) is None


def test_a_resend_key_and_a_sender_select_the_resend_mailer() -> None:
    built = main.build_mailer(
        settings(site_url="https://example.org", resend_api_key=KEY, mail_from=SENDER)
    )
    assert isinstance(built, ResendMailer)


def test_a_key_without_a_sender_stops_the_app() -> None:
    with pytest.raises(RuntimeError, match="GHOSTBUS_MAIL_FROM"):
        main.build_mailer(settings(resend_api_key=KEY))


def test_a_sender_without_a_key_is_no_mailer() -> None:
    # The data endpoints must start; sign-in answers 503 (ADR-018 decision 4).
    assert main.build_mailer(settings(mail_from=SENDER)) is None


def test_two_mailers_configured_stops_the_app(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="both"):
        main.build_mailer(settings(resend_api_key=KEY, mail_from=SENDER, mail_dir=str(tmp_path)))


def test_the_key_stays_out_of_the_settings_repr() -> None:
    assert KEY not in repr(settings(resend_api_key=KEY, mail_from=SENDER))


def test_mail_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHOSTBUS_DATABASE_URL", "postgresql+psycopg://u@localhost/x")
    monkeypatch.setenv("GHOSTBUS_RESEND_API_KEY", KEY)
    monkeypatch.setenv("GHOSTBUS_MAIL_FROM", SENDER)
    loaded = from_env()
    assert loaded.resend_api_key == KEY
    assert loaded.mail_from == SENDER

    # A pasted value often ends in a newline; an httpx header would refuse it at send time.
    monkeypatch.setenv("GHOSTBUS_RESEND_API_KEY", f" {KEY}\n")
    assert from_env().resend_api_key == KEY

    # An empty or blank variable (compose passes "" when the parameter doesn't exist) is unset.
    monkeypatch.setenv("GHOSTBUS_RESEND_API_KEY", " ")
    monkeypatch.setenv("GHOSTBUS_MAIL_FROM", "")
    assert from_env().resend_api_key is None
    assert from_env().mail_from is None
