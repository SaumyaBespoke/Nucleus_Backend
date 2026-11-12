"""Shared test database safeguards.

Unit tests do not open PostgreSQL. Integration fixtures read
``TEST_DATABASE_URL`` only. They connect only when that URL names
``nucleus_alembic_scratch``. ``DATABASE_URL`` is never used as a fallback.
"""

import os
from urllib.parse import urlparse

import pytest
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

load_dotenv()

SCRATCH_DATABASE_NAME = "nucleus_alembic_scratch"
PROTECTED_DATABASES = frozenset({"nucleus", "nucleus_drift_copy"})
LEDGER_TABLES = (
    "nc_user",
    "nc_employee_details",
    "nc_leave_policy",
    "nc_leave_type",
    "nc_leave_balance",
    "nc_leave_balance_bucket",
    "nc_leave_request",
    "nc_leave_request_day",
    "nc_leave_request_action",
    "nc_leave_cancellation",
    "nc_leave_cancellation_day",
    "nc_leave_allocation",
    "nc_leave_transaction",
)
_TEST_SCHEMA = "leave_ledger_it"


def database_name(url: str) -> str:
    """Return the database name from a SQLAlchemy or libpq URL."""
    return urlparse(url).path.lstrip("/").split("/")[0]


def scratch_database_url() -> str:
    """Return ``TEST_DATABASE_URL`` after proving it names the scratch database.

    This reads no other URL. A missing, non-PostgreSQL, or differently named
    target aborts before a connection is opened.
    """

    url = os.environ.get("TEST_DATABASE_URL")
    if url is None or url.strip() == "":
        pytest.fail(
            "TEST_DATABASE_URL is missing. Refusing to fall back to DATABASE_URL.",
            pytrace=False,
        )
    parsed = urlparse(url.strip())
    if not parsed.scheme.startswith("postgres"):
        pytest.fail(
            "TEST_DATABASE_URL must be a PostgreSQL URL.",
            pytrace=False,
        )
    name = database_name(url.strip())
    if name in PROTECTED_DATABASES or name != SCRATCH_DATABASE_NAME:
        pytest.fail(
            "TEST_DATABASE_URL must name nucleus_alembic_scratch. "
            f"Refusing database {name!r}.",
            pytrace=False,
        )
    return url.strip()


def _require_current_database(connection) -> None:
    current = connection.execute(text("SELECT current_database()")).scalar_one()
    if current != SCRATCH_DATABASE_NAME:
        pytest.fail(
            "PostgreSQL connection is not nucleus_alembic_scratch. "
            f"Refusing database {current!r}.",
            pytrace=False,
        )


@pytest.fixture(scope="session", autouse=True)
def refuse_unapproved_test_database() -> None:
    """Abort the session when a configured test URL is not the scratch database."""

    if os.environ.get("TEST_DATABASE_URL") is None:
        return
    scratch_database_url()


@pytest.fixture(scope="session")
def postgres_engine():
    """Schema ``leave_ledger_it`` on the scratch database.

    The database name is checked on the URL and again with
    ``current_database()`` before any schema change. The schema is removed
    only when this fixture created it and the connection is still the scratch
    database.
    """

    url = scratch_database_url()
    database = create_engine(url)
    created_schema = False
    try:
        with database.begin() as connection:
            _require_current_database(connection)
            connection.execute(
                text(
                    "SELECT make_date(2026, 1, 1), btrim(' x '), trunc(1.9), "
                    "EXTRACT(YEAR FROM DATE '2026-11-20')"
                )
            )
            existing = connection.execute(
                text(
                    "SELECT schema_name FROM information_schema.schemata "
                    "WHERE schema_name = :schema"
                ),
                {"schema": _TEST_SCHEMA},
            ).scalar_one_or_none()
            if existing is None:
                connection.execute(text(f"CREATE SCHEMA {_TEST_SCHEMA}"))
                created_schema = True
        import models.employeeDetails  # noqa: F401
        import models.leave_balance  # noqa: F401
        import models.leave_ledger  # noqa: F401
        import models.leave_policy  # noqa: F401
        import models.leave_request  # noqa: F401
        from database import Base

        translated = database.execution_options(
            schema_translate_map={None: _TEST_SCHEMA}
        )
        with translated.connect() as connection:
            _require_current_database(connection)
        Base.metadata.create_all(
            translated,
            tables=[Base.metadata.tables[name] for name in LEDGER_TABLES],
        )
        yield translated
    finally:
        if created_schema:
            with database.begin() as connection:
                _require_current_database(connection)
                connection.execute(text(f"DROP SCHEMA IF EXISTS {_TEST_SCHEMA} CASCADE"))
        database.dispose()


@pytest.fixture
def postgres_db(postgres_engine):
    """One rolled-back transaction on the scratch database."""

    connection = postgres_engine.connect()
    transaction = connection.begin()
    session = None
    try:
        _require_current_database(connection)
        session = Session(bind=connection, join_transaction_mode="create_savepoint")
        yield session
    finally:
        if session is not None:
            session.close()
        transaction.rollback()
        connection.close()
