"""Run Alembic migrations from code (deploy script, tests) without an alembic.ini.

The migration scripts live in `ghostbus_api/alembic/` so they ship inside the API image.
The database URL comes from the caller; it is never read from a committed file.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config

SCRIPT_LOCATION = Path(__file__).parent / "alembic"


def _config(database_url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(SCRIPT_LOCATION))
    # Alembic's config uses %-interpolation; escape any % in a password.
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def upgrade_to_head(database_url: str) -> None:
    command.upgrade(_config(database_url), "head")


def downgrade_to_base(database_url: str) -> None:
    command.downgrade(_config(database_url), "base")


def downgrade_to(database_url: str, revision: str) -> None:
    """Step back to one revision. For tests that prove a migration undoes only itself."""
    command.downgrade(_config(database_url), revision)


def main() -> None:
    """`python -m ghostbus_api.migrations`: upgrade $GHOSTBUS_DATABASE_URL to head (make migrate).

    The URL comes from the environment only, and connection errors are reported without it:
    libpq's messages can quote the URL, password included (hard rule 9).
    """
    import os
    import sys

    from alembic.util.exc import CommandError
    from sqlalchemy.exc import SQLAlchemyError

    url = os.environ.get("GHOSTBUS_DATABASE_URL")
    if not url:
        sys.exit("GHOSTBUS_DATABASE_URL is not set")
    try:
        upgrade_to_head(url)
    except SQLAlchemyError:
        sys.exit("cannot migrate with GHOSTBUS_DATABASE_URL (check the URL); details withheld")
    except CommandError as error:
        # e.g. the database is at a revision this image doesn't know (it's older than the schema).
        sys.exit(f"migration failed: {error}")


if __name__ == "__main__":
    main()
