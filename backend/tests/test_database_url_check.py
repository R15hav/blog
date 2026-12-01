"""Tests for the container's DATABASE_URL check (app/database/url_check.py, #120).

Run from backend/:
    uv run python -m unittest discover -s tests -v
"""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _isolated_db  # noqa: E402,F401  (keeps this module's imports consistent with the suite)

from app.database.url_check import DatabaseUrlError, validate_container_database_url  # noqa: E402

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER, PASSWORD = "secretuser", "S3cretPw-not-for-logs"

REJECTED = [
    (None, "is not set"),
    ("", "is not set"),
    ("   ", "is not set"),
    ("not a url", "is not a valid URL"),
    (f"{USER}:{PASSWORD}@db/paper", "is not a valid URL"),
    ("sqlite+aiosqlite:///./test.db", "points to SQLite"),
    ("sqlite:////data/paper.db", "points to SQLite"),
    (f"mysql://{USER}:{PASSWORD}@db/paper", "supported PostgreSQL scheme"),
    (f"postgress://{USER}:{PASSWORD}@db/paper", "supported PostgreSQL scheme"),
    (f"postgresql://{USER}:{PASSWORD}@db", "does not name a database"),
    (f"postgresql://{USER}:{PASSWORD}@db/", "does not name a database"),
    (f"postgresql://{USER}:{PASSWORD}@/paper", "does not name a host"),
    (f"postgresql://{USER}:{PASSWORD}@db:notaport/paper", "is not a valid URL"),
    (f"postgresql://{USER}:{PASSWORD}@db/paper?sslmode=bogus", "invalid SSL settings"),
    (f"postgresql://{USER}:{PASSWORD}@db/paper?sslmode=disable&ssl=true", "invalid SSL settings"),
    (f"postgresql://{USER}:{PASSWORD}@db/paper?sslmode=disable&sslmode=require", "invalid SSL settings"),
    # No user and no host: app.database.connection rebuilds this as "postgresql+asyncpg:/paper"
    # (urlunsplit drops the empty "//"), which the engine cannot parse either. The
    # Unix-socket form with a user (accepted below) is what the parser supports today.
    ("postgresql:///paper?host=/var/run/postgresql", "is not a valid URL"),
]

ACCEPTED = [
    f"postgres://{USER}:{PASSWORD}@db/paper",
    f"postgresql://{USER}:{PASSWORD}@db:5432/paper",
    f"postgresql+asyncpg://{USER}:{PASSWORD}@db:5432/paper?sslmode=disable",
    f"POSTGRESQL://{USER}:{PASSWORD}@db/paper?sslmode=require",
    f"postgresql://{USER}:{PASSWORD}@db.example.com/paper?sslmode=verify-full",
    f"postgresql://{USER}:{PASSWORD}@db/paper?ssl=false",
    f"postgresql://{USER}@db/paper",
    f"postgresql://{USER}@/paper?host=/var/run/postgresql",  # Unix socket
]


class ValidateContainerDatabaseUrlTests(unittest.TestCase):
    def test_rejected_values(self):
        for value, reason in REJECTED:
            with self.subTest(value=value):
                with self.assertRaises(DatabaseUrlError) as ctx:
                    validate_container_database_url(value)
                self.assertIn(reason, str(ctx.exception))

    def test_accepted_values(self):
        for value in ACCEPTED:
            with self.subTest(value=value):
                validate_container_database_url(value)

    def test_messages_never_disclose_the_url_or_credentials(self):
        for value, _ in REJECTED:
            if not value or not value.strip():
                continue
            with self.subTest(value=value):
                with self.assertRaises(DatabaseUrlError) as ctx:
                    validate_container_database_url(value)
                message = str(ctx.exception)
                for secret in (PASSWORD, USER, value):
                    self.assertNotIn(secret, message)

    def test_messages_show_the_expected_format(self):
        with self.assertRaises(DatabaseUrlError) as ctx:
            validate_container_database_url("sqlite+aiosqlite:///./test.db")
        self.assertIn("postgresql://USER:PASSWORD@HOST:5432/DATABASE", str(ctx.exception))


class CheckCommandTests(unittest.TestCase):
    """`python -m app.database.url_check` is what deploy/start.sh runs."""

    def _run(self, database_url):
        env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
        if database_url is not None:
            env["DATABASE_URL"] = database_url
        return subprocess.run([sys.executable, "-m", "app.database.url_check"], cwd=BACKEND_DIR,
                              env=env, capture_output=True, text=True, timeout=60)

    def test_missing_url_exits_1_with_message(self):
        r = self._run(None)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("DATABASE_URL is not set", r.stderr)
        self.assertEqual(r.stdout, "")

    def test_sqlite_url_exits_1(self):
        r = self._run("sqlite+aiosqlite:///./test.db")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("points to SQLite", r.stderr)

    def test_invalid_url_output_hides_credentials(self):
        r = self._run(f"postgresql://{USER}:{PASSWORD}@/paper")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn(PASSWORD, r.stdout + r.stderr)
        self.assertNotIn(USER, r.stdout + r.stderr)

    def test_valid_url_exits_0(self):
        r = self._run(f"postgresql://{USER}:{PASSWORD}@db:5432/paper?sslmode=disable")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DATABASE_URL OK", r.stdout)
        self.assertNotIn(PASSWORD, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
