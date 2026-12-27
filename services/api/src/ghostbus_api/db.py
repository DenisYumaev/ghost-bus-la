"""The pooled engine (ADR-013): sync SQLAlchemy Core over psycopg 3, with server-side timeouts
so a runaway query can't hold a worker and a forgotten transaction can't hold the serving-table
locks that publish's swap waits for (ADR-007)."""

from sqlalchemy import Engine, create_engine

STATEMENT_TIMEOUT_MS = 5_000
IDLE_IN_TRANSACTION_TIMEOUT_MS = 10_000


def make_engine(database_url: str) -> Engine:
    if database_url.startswith("postgresql://"):
        database_url = "postgresql+psycopg://" + database_url.removeprefix("postgresql://")
    return create_engine(
        database_url,
        pool_size=5,
        max_overflow=5,
        pool_pre_ping=True,
        # Error messages name the statement but never its parameters: those can be a rider's
        # email or address, and errors end up in logs.
        hide_parameters=True,
        pool_timeout=3,  # a request waits at most 3 s for a connection, then gets a 503
        connect_args={
            "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS}"
            f" -c idle_in_transaction_session_timeout={IDLE_IN_TRANSACTION_TIMEOUT_MS}",
            "application_name": "ghostbus-api",
        },
    )


def storable_text(value: str) -> bool:
    """Whether PostgreSQL text can hold `value`. It refuses NUL and unpaired surrogates (which
    have no UTF-8 form), and sending either is an error that would surface as a 500. Check text
    from a request before it becomes a query parameter. Deliberately no stricter: ids come from
    Metro, and refusing merely unusual characters could refuse a cursor this API issued."""
    return not any(c == "\x00" or "\ud800" <= c <= "\udfff" for c in value)
