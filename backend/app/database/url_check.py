"""Container check: DATABASE_URL must name a PostgreSQL database.

The application itself defaults to SQLite when DATABASE_URL is unset (local
development and tests rely on that). In the Docker image that default would
store everything inside the container's own filesystem, where replacing the
container loses it, so deploy/start.sh runs this check before migrations:

    python -m app.database.url_check

It only validates the configuration and never connects; an unreachable
database or wrong credentials are reported by the migrations that follow.
Parsing reuses the application's own rules: the PostgreSQL schemes and SSL
handling of app.database.connection, and SQLAlchemy's URL parser (the one the
engine uses). Messages never include the URL, the user name or the password.
"""
from __future__ import annotations

import os
import sys
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

from app.database.connection import _POSTGRES_SCHEMES, database_settings

EXPECTED_FORMAT = (
    "Expected: postgresql://USER:PASSWORD@HOST:5432/DATABASE "
    "(postgres:// and postgresql+asyncpg:// also work; add ?sslmode=disable for a "
    "database without SSL, as docker-compose.yml does). The Docker image requires "
    "PostgreSQL; SQLite is only for local development."
)


class DatabaseUrlError(ValueError):
    """DATABASE_URL is missing or not a usable PostgreSQL URL."""


def _fail(reason: str) -> DatabaseUrlError:
    return DatabaseUrlError(f"DATABASE_URL {reason}. {EXPECTED_FORMAT}")


def validate_container_database_url(raw: str | None) -> None:
    """Raise DatabaseUrlError unless raw is a well-formed PostgreSQL URL."""
    if raw is None or not raw.strip():
        raise _fail("is not set")

    scheme = raw.split("://", 1)[0].strip().lower() if "://" in raw else ""
    if not scheme:
        raise _fail("is not a valid URL")
    if scheme.split("+", 1)[0] == "sqlite":
        raise _fail("points to SQLite, which would store data inside the container")
    if scheme not in _POSTGRES_SCHEMES:
        raise _fail("does not use a supported PostgreSQL scheme")

    try:
        settings = database_settings(raw)  # sslmode/ssl rules, scheme normalisation
    except ValueError as exc:  # its messages name only the sslmode/ssl values
        raise _fail(f"has invalid SSL settings ({exc})") from None

    try:
        url = make_url(settings.url)
        url.port  # noqa: B018 -- a non-numeric port raises here
        urlsplit(raw).port
    except Exception:  # never echo the parser's message: it can contain the URL
        raise _fail("is not a valid URL") from None

    if not url.database:
        raise _fail("does not name a database")
    # A Unix-socket connection gives its directory as ?host=/path instead.
    if not url.host and not url.query.get("host"):
        raise _fail("does not name a host")


def main() -> int:
    try:
        validate_container_database_url(os.environ.get("DATABASE_URL"))
    except DatabaseUrlError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("DATABASE_URL OK (PostgreSQL)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
