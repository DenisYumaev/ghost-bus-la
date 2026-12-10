"""Settings from the environment (never from files in the repo; hard rule 9)."""

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    database_url: str
    # The public site, for links in responses and emails (method page, problem types, sign-in).
    site_url: str = "http://localhost:3000"
    # /readyz fails when the newest successful publish is older than this (API spec 4.4).
    max_data_age_minutes: int = 60
    # Origins whose pages may call the API with the session cookie and change state (API spec
    # sections 3 and 5.3). Empty means the site itself.
    allowed_origins: tuple[str, ...] = ()
    # The session cookie's Domain attribute. None gives a host-only cookie, which only the API's
    # own host ever receives; the parent domain also shows it to the site's server (ADR-009).
    cookie_domain: str | None = None
    # Development only: sign-in emails are appended to a file in this directory (FileMailer).
    mail_dir: str | None = None
    # Production email (ADR-032): Resend's API key, kept out of the repr, and the From header,
    # for example "LA Bus Reliability <signin@mail.labusreliability.com>". The key selects the
    # mailer and then needs the sender; a sender with no key is ignored (no mailer).
    resend_api_key: str | None = field(default=None, repr=False)
    mail_from: str | None = None

    @property
    def origins(self) -> tuple[str, ...]:
        return self.allowed_origins or (self.site_url,)

    @property
    def public(self) -> bool:
        """Served to real riders: the site is on https."""
        return self.site_url.startswith("https://")


def from_env() -> Settings:
    url = os.environ.get("GHOSTBUS_DATABASE_URL")
    if not url:
        raise RuntimeError("GHOSTBUS_DATABASE_URL is not set")
    listed = os.environ.get("GHOSTBUS_ALLOWED_ORIGINS", "").split(",")
    return Settings(
        database_url=url,
        # No trailing slash: links are built as site_url + path, and a browser's Origin header
        # never ends in one.
        site_url=os.environ.get("GHOSTBUS_SITE_URL", Settings.site_url).rstrip("/"),
        allowed_origins=tuple(o.strip().rstrip("/") for o in listed if o.strip()),
        cookie_domain=os.environ.get("GHOSTBUS_COOKIE_DOMAIN") or None,
        mail_dir=os.environ.get("GHOSTBUS_MAIL_DIR") or None,
        # Stripped: a pasted key often ends in a newline, which would fail every send.
        resend_api_key=os.environ.get("GHOSTBUS_RESEND_API_KEY", "").strip() or None,
        mail_from=os.environ.get("GHOSTBUS_MAIL_FROM", "").strip() or None,
    )
