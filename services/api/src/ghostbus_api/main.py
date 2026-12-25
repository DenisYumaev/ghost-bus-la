"""The app factory (API spec section 10)."""

from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ghostbus_api import problems
from ghostbus_api.db import make_engine
from ghostbus_api.mail import FileMailer, Mailer, ResendMailer
from ghostbus_api.routers import (
    auth,
    cancellations,
    commutes,
    health,
    lines,
    meta,
    system,
    trips,
)
from ghostbus_api.settings import Settings, from_env


def los_angeles_today() -> date:
    """The rider's local date (hard rule 5; ADR-028)."""
    return datetime.now(ZoneInfo("America/Los_Angeles")).date()


def build_mailer(settings: Settings) -> Mailer | None:
    """The mailer the environment configures, or None when sign-in email isn't set up (the
    public data endpoints must start regardless; ADR-018 decision 4). A key without a sender,
    or two mailers at once, stops the app: guessing which was meant could send real riders'
    links to a file, or nowhere. A sender without a key is simply no mailer."""
    if settings.resend_api_key is not None and settings.mail_dir is not None:
        raise RuntimeError(
            "both GHOSTBUS_RESEND_API_KEY and GHOSTBUS_MAIL_DIR are set: choose one mailer"
        )
    if settings.resend_api_key is not None:
        if settings.mail_from is None:
            raise RuntimeError("GHOSTBUS_RESEND_API_KEY is set but GHOSTBUS_MAIL_FROM is not")
        return ResendMailer(settings.resend_api_key, settings.mail_from)
    if settings.mail_dir is None:
        return None
    if settings.public:
        raise RuntimeError(
            "GHOSTBUS_MAIL_DIR selects FileMailer, which stores sign-in links in a file: "
            "not allowed when the site is public (https)"
        )
    return FileMailer(Path(settings.mail_dir))


def _check_origins(origins: tuple[str, ...]) -> None:
    """Each allowed origin must be exactly scheme://host[:port]. A wildcard, "null" or a bare
    host would quietly widen or break the CSRF check, so they stop the app from starting."""
    for origin in origins:
        parts = urlsplit(origin)
        exact = f"{parts.scheme}://{parts.netloc}"
        valid = parts.scheme in ("http", "https") and parts.hostname and origin == exact
        if not valid or "*" in origin:
            raise RuntimeError(f"not a valid allowed origin (want https://host): {origin!r}")


def create_app(
    database_url: str | None = None,
    today: Callable[[], date] = los_angeles_today,
    *,
    settings: Settings | None = None,
    mailer: Mailer | None = None,
) -> FastAPI:
    if settings is None:
        settings = Settings(database_url=database_url) if database_url else from_env()
    _check_origins(settings.origins)
    app = FastAPI(
        title="LA Bus Reliability API",
        description=(
            "Reliability of LA Metro bus lines. Not affiliated with LA Metro. "
            "Examples in this document are illustrative, not measured."
        ),
        version="0.1.0",
        openapi_url="/v1/openapi.json",
        docs_url="/v1/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.engine = make_engine(settings.database_url)
    app.state.today = today  # injectable, so tests can pin the date
    app.state.mailer = mailer or build_mailer(settings)
    problems.install(app)
    # Only the site's own pages may read responses with the rider's cookie attached, or send
    # the JSON requests that change state (API spec section 3). Never a wildcard.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "If-None-Match"],
        expose_headers=["ETag", "X-Request-Id"],
        max_age=600,
    )
    app.include_router(health.router)
    app.include_router(lines.router)
    app.include_router(system.router)
    app.include_router(trips.router)
    app.include_router(meta.router)
    app.include_router(cancellations.router)
    app.include_router(auth.router)
    app.include_router(commutes.router)
    return app
