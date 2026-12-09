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
    "nc_leave_accrual_assessment",
    "nc_leave_encashment",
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


def _ensure_encashment_entry_type(connection) -> None:
    """A test schema created before the encashment entry type existed keeps the old check.

    Mirrors migration 20261210_33 on the reused ``leave_ledger_it`` schema only.
    """
    from models.leave_ledger import _ENTRY_TYPES

    _require_current_database(connection)
    allowed = ", ".join(f"'{name}'" for name in _ENTRY_TYPES)
    connection.execute(text(
        f"ALTER TABLE {_TEST_SCHEMA}.nc_leave_transaction "
        "DROP CONSTRAINT IF EXISTS ck_nc_leave_transaction_entry_type"
    ))
    connection.execute(text(
        f"ALTER TABLE {_TEST_SCHEMA}.nc_leave_transaction ADD CONSTRAINT ck_nc_leave_transaction_entry_type "
        f"CHECK (entry_type IN ({allowed}))"
    ))


def _ensure_employee_employment_columns(connection) -> None:
    """Add the Phase 13.3 columns to the existing scratch employee table.

    ``create_all`` does not alter a table that already exists. The statements
    name ``leave_ledger_it`` explicitly and run only after
    ``current_database()`` is the scratch database.
    """

    connection.execute(
        text(
            "ALTER TABLE leave_ledger_it.nc_employee_details "
            "ADD COLUMN IF NOT EXISTS reporting_manager_user_id UUID, "
            "ADD COLUMN IF NOT EXISTS date_of_joining DATE, "
            "ADD COLUMN IF NOT EXISTS last_working_date DATE"
        )
    )
    connection.execute(
        text(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1
                    FROM pg_constraint AS constraint_row
                    JOIN pg_class AS table_row
                      ON table_row.oid = constraint_row.conrelid
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = table_row.relnamespace
                    WHERE namespace.nspname = 'leave_ledger_it'
                      AND table_row.relname = 'nc_employee_details'
                      AND constraint_row.conname = 'ck_nc_employee_details_employment_dates'
                ) THEN
                    ALTER TABLE leave_ledger_it.nc_employee_details
                        ADD CONSTRAINT ck_nc_employee_details_employment_dates
                        CHECK (
                            last_working_date IS NULL
                            OR date_of_joining IS NULL
                            OR last_working_date >= date_of_joining
                        );
                END IF;
                IF NOT EXISTS (
                    SELECT 1
                    FROM pg_constraint AS constraint_row
                    JOIN pg_class AS source_table
                      ON source_table.oid = constraint_row.conrelid
                    JOIN pg_namespace AS source_namespace
                      ON source_namespace.oid = source_table.relnamespace
                    JOIN pg_class AS referenced_table
                      ON referenced_table.oid = constraint_row.confrelid
                    JOIN pg_namespace AS referenced_namespace
                      ON referenced_namespace.oid = referenced_table.relnamespace
                    JOIN pg_attribute AS source_column
                      ON source_column.attrelid = constraint_row.conrelid
                     AND source_column.attnum = constraint_row.conkey[1]
                    JOIN pg_attribute AS referenced_column
                      ON referenced_column.attrelid = constraint_row.confrelid
                     AND referenced_column.attnum = constraint_row.confkey[1]
                    WHERE source_namespace.nspname = 'leave_ledger_it'
                      AND source_table.relname = 'nc_employee_details'
                      AND constraint_row.contype = 'f'
                      AND constraint_row.conname = 'fk_nc_employee_details_reporting_manager_user_id'
                      AND cardinality(constraint_row.conkey) = 1
                      AND source_column.attname = 'reporting_manager_user_id'
                      AND referenced_namespace.nspname = 'leave_ledger_it'
                      AND referenced_table.relname = 'nc_user'
                      AND referenced_column.attname = 'user_id'
                      AND constraint_row.confdeltype = 'a'
                ) THEN
                    ALTER TABLE leave_ledger_it.nc_employee_details
                        ADD CONSTRAINT fk_nc_employee_details_reporting_manager_user_id
                        FOREIGN KEY (reporting_manager_user_id)
                        REFERENCES leave_ledger_it.nc_user (user_id)
                        ON DELETE NO ACTION;
                END IF;
            END $$
            """
        )
    )
    # 20261207_28: recipients can clear notifications (skipped when the table is absent).
    connection.execute(
        text(
            "DO $$ BEGIN "
            "IF to_regclass('leave_ledger_it.nc_notification') IS NOT NULL THEN "
            "ALTER TABLE leave_ledger_it.nc_notification ADD COLUMN IF NOT EXISTS cleared_at TIMESTAMPTZ; "
            "END IF; END $$"
        )
    )
    connection.execute(
        text(
            "CREATE INDEX IF NOT EXISTS "
            "ix_nc_employee_details_reporting_manager_user_id "
            "ON leave_ledger_it.nc_employee_details (reporting_manager_user_id)"
        )
    )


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
        import models.leave_encashment  # noqa: F401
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
        with translated.begin() as connection:
            _require_current_database(connection)
            _ensure_employee_employment_columns(connection)
            _ensure_encashment_entry_type(connection)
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


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """Rate-limit counters are per process; start and end every test with none."""
    from services.rate_limit import limiter

    limiter.backend.clear()
    yield
    limiter.backend.clear()
