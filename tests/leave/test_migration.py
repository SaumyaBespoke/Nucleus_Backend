"""Phase 13.6 proof on the disposable database nucleus_phase13_migration.

The server host, port, and user are copied from the configured URL so the
connection reaches the local PostgreSQL server. The database name is replaced
and checked before any statement. This module never opens ``nucleus``,
``nucleus_drift_copy``, or ``nucleus_alembic_scratch``, and it does not use
the scratch fixture.
"""

import itertools
import os
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlparse, urlunparse

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from dotenv import load_dotenv
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.user import nc_user
from security import create_jwt_token
from services.leave.accrual_service import accrue_month

TARGET_DATABASE = "nucleus_phase13_migration"
ADMIN_DATABASE = "postgres"
FORBIDDEN = frozenset({"nucleus", "nucleus_drift_copy", "nucleus_alembic_scratch"})
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
LEAVE_TABLES = (
    "nc_leave_policy",
    "nc_leave_type",
    "nc_company_holiday",
    "nc_leave_balance",
    "nc_leave_balance_bucket",
    "nc_leave_request",
    "nc_leave_request_day",
    "nc_leave_allocation",
    "nc_leave_request_action",
    "nc_leave_cancellation",
    "nc_leave_cancellation_day",
    "nc_leave_transaction",
    "nc_leave_outbox",
    "nc_notification",
)
LEGACY_BALANCE = (
    "leave_balance_code",
    "job_code",
    "leave_type",
    "leave_per_year",
    "carry_forward",
    "leave_used",
    "status",
    "updated_by",
    "update_datetime",
    "f1",
    "f2",
)
LEGACY_REQUEST = (
    "leave_request_code",
    "job_code",
    "leave_type",
    "leave_count",
    "approvedBy",
    "leave_comment",
    "status",
    "updated_by",
    "update_datetime",
    "f1",
    "f2",
)
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_CODES = itertools.count(380000)


def _future_monday(days_ahead: int = 14) -> date:
    """A Monday at least two weeks ahead, so the proof request is never retroactive."""
    start = date.today() + timedelta(days=days_ahead)
    return start + timedelta(days=(7 - start.weekday()) % 7)


MONDAY = _future_monday()
YEAR = MONDAY.year  # balances are credited in the leave year of the requested day


def _redact(value: str) -> str:
    return re.sub(r"://([^:/@]+):[^@]+@", r"://\1:***@", value)


def _target_url() -> str:
    load_dotenv()
    configured = os.environ.get("DATABASE_URL", "")
    parsed = urlparse(configured)
    if parsed.hostname not in LOCAL_HOSTS:
        pytest.fail(
            f"Refusing non-local PostgreSQL host {parsed.hostname!r}.",
            pytrace=False,
        )
    if not parsed.scheme.startswith("postgres") or not parsed.username:
        pytest.fail("The configured server URL is not a PostgreSQL URL.", pytrace=False)
    port = parsed.port or 5432
    netloc = f"{parsed.username}:***@{parsed.hostname}:{port}"
    display = urlunparse((parsed.scheme, netloc, f"/{TARGET_DATABASE}", "", "", ""))
    print(f"migration target: {display}")
    password = parsed.password or ""
    actual_netloc = f"{parsed.username}:{password}@{parsed.hostname}:{port}"
    url = urlunparse((parsed.scheme, actual_netloc, f"/{TARGET_DATABASE}", "", "", ""))
    name = urlparse(url).path.lstrip("/").split("/")[0]
    if name != TARGET_DATABASE or name in FORBIDDEN:
        pytest.fail(f"Refusing database {name!r}.", pytrace=False)
    return url


def _admin_url(target_url: str) -> str:
    parsed = urlparse(target_url)
    return urlunparse(parsed._replace(path=f"/{ADMIN_DATABASE}"))


def _require_database(connection, expected: str) -> None:
    current = connection.execute(text("SELECT current_database()")).scalar_one()
    if current != expected or current in FORBIDDEN or current != expected:
        pytest.fail(
            f"Connected to {current!r}; expected {expected!r}.",
            pytrace=False,
        )


def _prepare_database(target_url: str) -> str:
    admin = create_engine(_admin_url(target_url), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            _require_database(connection, ADMIN_DATABASE)
            server = connection.execute(
                text(
                    "SELECT current_setting('server_version'), "
                    "inet_server_addr()::text, inet_server_port()"
                )
            ).one()
            print(
                "postgres server: "
                f"version={server[0]} address={server[1]} port={server[2]} "
                f"admin_database={ADMIN_DATABASE}"
            )
            exists = connection.execute(
                text(
                    "SELECT 1 FROM pg_database "
                    "WHERE datname = 'nucleus_phase13_migration'"
                )
            ).scalar()
            state = "already existed" if exists else "was not present"
            if exists:
                connection.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = 'nucleus_phase13_migration' "
                        "AND pid <> pg_backend_pid()"
                    )
                )
                connection.execute(text("DROP DATABASE nucleus_phase13_migration"))
            connection.execute(text("CREATE DATABASE nucleus_phase13_migration"))
            created = connection.execute(
                text(
                    "SELECT datname FROM pg_database "
                    "WHERE datname = 'nucleus_phase13_migration'"
                )
            ).scalar_one()
            if created != TARGET_DATABASE:
                pytest.fail(f"Database creation returned {created!r}.", pytrace=False)
            return state
    except Exception as exc:
        pytest.fail(_redact(str(exc)), pytrace=False)
    finally:
        admin.dispose()


def _engine(target_url: str) -> Engine:
    engine = create_engine(target_url)
    with engine.connect() as connection:
        _require_database(connection, TARGET_DATABASE)
    return engine


def _migrate(engine: Engine, revision: str, *, downgrade: bool) -> None:
    """Run one Alembic command and commit it on the disposable database.

    SQLAlchemy 2 begins a transaction on checkout. Alembic then uses a
    savepoint. ``engine.begin()`` commits that outer transaction after the
    command returns, which is what makes the revision durable.
    """

    config = Config(os.path.join(ROOT, "alembic.ini"))
    try:
        with engine.begin() as connection:
            _require_database(connection, TARGET_DATABASE)
            config.attributes["connection"] = connection
            if downgrade:
                command.downgrade(config, revision)
            else:
                command.upgrade(config, revision)
    except Exception as exc:
        pytest.fail(_redact(str(exc)), pytrace=False)


def _version(engine: Engine) -> str:
    with engine.connect() as connection:
        _require_database(connection, TARGET_DATABASE)
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _names(connection, sql: str, table_name: str) -> set[str]:
    return set(connection.execute(text(sql), {"table_name": table_name}).scalars())


def _assert_new_schema(engine: Engine) -> None:
    from database import Base
    import models.leaves  # noqa: F401

    with engine.connect() as connection:
        _require_database(connection, TARGET_DATABASE)
        present = set(
            connection.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename = ANY(:names)"
                ),
                {"names": list(LEAVE_TABLES)},
            ).scalars()
        )
        assert present == set(LEAVE_TABLES)
        duplicates = connection.execute(
            text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                "GROUP BY indexname HAVING count(*) > 1"
            )
        ).scalars().all()
        assert duplicates == []
        for table_name in LEAVE_TABLES:
            table = Base.metadata.tables[table_name]
            columns = _names(
                connection,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :table_name",
                table_name,
            )
            assert set(table.columns.keys()) <= columns
            checks = _names(
                connection,
                "SELECT conname FROM pg_constraint "
                "WHERE contype = 'c' AND conrelid = CAST(:table_name AS regclass)",
                table_name,
            )
            for constraint in table.constraints:
                if constraint.name and constraint.name.startswith("ck_"):
                    assert constraint.name in checks
            indexes = _names(
                connection,
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename = :table_name",
                table_name,
            )
            for index in table.indexes:
                assert index.name in indexes
            deletes = connection.execute(
                text(
                    "SELECT confdeltype FROM pg_constraint "
                    "WHERE contype = 'f' AND conrelid = CAST(:table_name AS regclass)"
                ),
                {"table_name": table_name},
            ).scalars().all()
            assert deletes
            assert set(deletes) == {"a"}
        generated = connection.execute(
            text(
                "SELECT pg_class.relname, pg_attribute.attgenerated "
                "FROM pg_attribute "
                "JOIN pg_class ON pg_class.oid = pg_attribute.attrelid "
                "JOIN pg_namespace ON pg_namespace.oid = pg_class.relnamespace "
                "WHERE pg_namespace.nspname = 'public' "
                "AND pg_attribute.attname = 'available_quantity' "
                "AND pg_class.relname IN ('nc_leave_balance', 'nc_leave_balance_bucket') "
                "ORDER BY pg_class.relname"
            )
        ).all()
        assert [(row[0], row[1]) for row in generated] == [
            ("nc_leave_balance", "s"),
            ("nc_leave_balance_bucket", "s"),
        ]
        manager = connection.execute(
            text(
                "SELECT confdeltype FROM pg_constraint "
                "WHERE conname = 'nc_employee_details_reporting_manager_user_id_fkey'"
            )
        ).scalar_one()
        assert manager == "a"
        employment = connection.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_nc_employee_details_employment_dates'"
            )
        ).scalar_one()
        assert "last_working_date >= date_of_joining" in employment
        partials = dict(
            connection.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE indexname IN ("
                    "'uq_nc_leave_policy_one_current', "
                    "'uq_nc_company_holiday_current_date', "
                    "'uq_nc_leave_bucket_accrual_period', "
                    "'uq_nc_leave_request_day_active_session'"
                    ")"
                )
            ).all()
        )
        assert "effective_to IS NULL" in partials["uq_nc_leave_policy_one_current"]
        assert "is_current" in partials["uq_nc_company_holiday_current_date"]
        assert "accrual_period IS NOT NULL" in partials["uq_nc_leave_bucket_accrual_period"]
        assert "blocks_calendar = true" in partials["uq_nc_leave_request_day_active_session"]


def _assert_seed(engine: Engine) -> None:
    with engine.connect() as connection:
        _require_database(connection, TARGET_DATABASE)
        policy = connection.execute(
            text(
                "SELECT version_number, effective_from, effective_to, "
                "leave_year_start_month, leave_year_start_day, "
                "saturday_is_weekend, sunday_is_weekend, retroactive_window_days, "
                "expiry_notice_lead_days, approval_reminder_after_days, "
                "outbox_max_attempts, outbox_backoff_seconds, created_by "
                "FROM nc_leave_policy"
            )
        ).one()
        assert policy == (
            1,
            date(2026, 1, 1),
            None,
            1,
            1,
            True,
            True,
            7,
            None,
            2,  # 20261210_33: approval reminders after 2 days (HR policy, 1 Sep 2026)
            None,
            None,
            None,
        )
        types = connection.execute(
            text(
                "SELECT type_code, display_name, annual_entitlement, credit_method, "
                "prorate_for_new_joiner, credit_timing, allow_carry_forward, "
                "carry_forward_cap, expires_at_leave_year_end, is_paid, sort_order "
                "FROM nc_leave_type ORDER BY sort_order"
            )
        ).all()
        assert types == [
            # 20261210_33: EL no longer expires at year end (carried forward in full).
            ("EL", "Earned Leave", Decimal("24.0000"), "monthly", True, "month_end", True, Decimal("30.0000"), False, True, 3),
        ]
        assert connection.execute(text("SELECT to_regclass('public.nc_leave_hr_reviewer')")).scalar_one() is None


def _assert_legacy(engine: Engine) -> None:
    with engine.connect() as connection:
        _require_database(connection, TARGET_DATABASE)
        remaining = connection.execute(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                "AND tablename = ANY(:names)"
            ),
            {"names": list(LEAVE_TABLES)},
        ).scalars().all()
        assert set(remaining) == {"nc_leave_balance", "nc_leave_request"}
        balance = _names(
            connection,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :table_name",
            "nc_leave_balance",
        )
        request = _names(
            connection,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :table_name",
            "nc_leave_request",
        )
        assert balance == set(LEGACY_BALANCE)
        assert request == set(LEGACY_REQUEST)
        employee = connection.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'nc_employee_details' "
                "AND column_name IN ("
                "'reporting_manager_user_id', 'date_of_joining', 'last_working_date'"
                ")"
            )
        ).scalars().all()
        assert employee == []
        for table_name in ("nc_leave_balance", "nc_leave_request"):
            deletes = connection.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE contype = 'f' AND conrelid = CAST(:table_name AS regclass)"
                ),
                {"table_name": table_name},
            ).scalars().all()
            assert deletes
            assert all("ON DELETE" not in item for item in deletes)
            indexes = connection.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = 'public' AND tablename = :table_name"
                ),
                {"table_name": table_name},
            ).scalars().all()
            assert indexes == [f"{table_name}_pkey"]


def _auth(user_id: uuid.UUID) -> dict[str, str]:
    token = create_jwt_token("person@example.com", str(user_id))
    return {"Authorization": f"Bearer {token}"}


def _user(session, *, access_level: int = 1) -> nc_user:
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=access_level,
        status=1,
        deleted=False,
    )
    session.add(user)
    session.flush()
    return user


def _assert_api(engine: Engine) -> None:
    future_leave_date = MONDAY
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/1.0/leaves/balances" in paths
    assert "/api/1.0/leaves/requests" in paths
    assert "/api/1.0/leaves/approvals" in paths
    assert "/api/1.0/leaves/hr-reviewers" not in paths
    assert "/api/1.0/leaves/adjustments" in paths
    assert "/api/1.0/leaves/reports/balances.csv" in paths
    assert "/api/1.0/notifications" in paths
    assert "/api/1.0/createLeaves" not in paths

    sessions = sessionmaker(bind=engine)
    setup = sessions()
    try:
        _require_database(setup.connection(), TARGET_DATABASE)
        employee_user = _user(setup)
        manager = _user(setup)
        other_user = _user(setup)
        reviewer = _user(setup, access_level=5)
        outsider = _user(setup, access_level=3)
        employee = nc_EmployeeDetails(
            employee_code=next(_CODES),
            user_id=employee_user.user_id,
            first_name="Proof",
            deleted=False,
            date_of_joining=date(2026, 1, 1),
            reporting_manager_user_id=manager.user_id,
        )
        other = nc_EmployeeDetails(
            employee_code=next(_CODES),
            user_id=other_user.user_id,
            first_name="Other",
            deleted=False,
            date_of_joining=date(2026, 1, 1),
        )
        setup.add_all((employee, other))
        setup.flush()
        accrue_month(
            setup,
            employee.job_code,
            date(YEAR, 1, 31),
            as_of=date(YEAR, 1, 31),
        )
        setup.commit()
        job_code = employee.job_code
        employee_id = employee_user.user_id
        manager_id = manager.user_id
        other_id = other_user.user_id
        reviewer_id = reviewer.user_id
        outsider_id = outsider.user_id
    finally:
        setup.close()

    def override():
        session = sessions()
        try:
            _require_database(session.connection(), TARGET_DATABASE)
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override
    try:
        with TestClient(app) as client:
            missing = client.get("/api/1.0/leaves/balances")
            invalid = client.get(
                "/api/1.0/leaves/balances",
                headers={"Authorization": "Bearer not-a-token"},
            )
            assert missing.status_code in (401, 403)
            assert invalid.status_code == 401

            balances = client.get(
                "/api/1.0/leaves/balances",
                headers=_auth(employee_id),
                params={"leave_year": YEAR},
            )
            assert balances.status_code == 200
            assert balances.json()[0]["credited_quantity"] == "2"
            assert balances.json()[0]["available_quantity"] == "2"
            assert balances.json()[0]["type_code"] == "EL"

            applied = client.post(
                "/api/1.0/leaves/requests",
                headers=_auth(employee_id),
                json={
                    "type_code": "EL",
                    "start_date": future_leave_date.isoformat(),
                    "end_date": future_leave_date.isoformat(),
                    "portion": "full",
                    "reason": "clinic",
                },
            )
            assert applied.status_code == 200, applied.text
            code = applied.json()["leave_request_code"]
            history = client.get("/api/1.0/leaves/requests", headers=_auth(employee_id))
            detail = client.get(
                f"/api/1.0/leaves/requests/{code}",
                headers=_auth(employee_id),
            )
            hidden = client.get(
                f"/api/1.0/leaves/requests/{code}",
                headers=_auth(other_id),
            )
            assert [row["leave_request_code"] for row in history.json()] == [code]
            assert detail.status_code == 200
            assert hidden.status_code == 404

            queue = client.get("/api/1.0/leaves/approvals", headers=_auth(manager_id))
            refused = client.post(
                f"/api/1.0/leaves/requests/{code}/decision",
                headers=_auth(outsider_id),
                json={"decision": "reject", "reason": "not assigned"},
            )
            rejected = client.post(
                f"/api/1.0/leaves/requests/{code}/decision",
                headers=_auth(manager_id),
                json={"decision": "reject", "reason": "coverage"},
            )
            assert [row["leave_request_code"] for row in queue.json()] == [code]
            assert refused.status_code == 403
            assert rejected.status_code == 200
            assert rejected.json()["status"] == "rejected"
            released = client.get(
                "/api/1.0/leaves/balances",
                headers=_auth(employee_id),
                params={"leave_year": YEAR},
            )
            assert released.json()[0]["available_quantity"] == "2"
            assert released.json()[0]["reserved_quantity"] == "0"

            second = client.post(
                "/api/1.0/leaves/requests",
                headers=_auth(employee_id),
                json={
                    "type_code": "EL",
                    "start_date": future_leave_date.isoformat(),
                    "end_date": future_leave_date.isoformat(),
                    "portion": "full",
                    "reason": "approved then cancelled",
                },
            )
            assert second.status_code == 200, second.text
            second_code = second.json()["leave_request_code"]
            session_ids = [row["leave_request_day_id"] for row in second.json()["sessions"]]
            approved = client.post(
                f"/api/1.0/leaves/requests/{second_code}/decision",
                headers=_auth(manager_id),
                json={"decision": "approve", "comment": "agreed"},
            )
            assert approved.status_code == 200
            assert approved.json()["status"] == "approved"
            cancelled = client.post(
                f"/api/1.0/leaves/requests/{second_code}/cancellations",
                headers=_auth(employee_id),
                json={"session_ids": session_ids, "reason": "plans changed"},
            )
            assert cancelled.status_code == 200, cancelled.text
            restored = client.get(
                "/api/1.0/leaves/balances",
                headers=_auth(employee_id),
                params={"leave_year": YEAR},
            )
            assert restored.json()[0]["used_quantity"] == "0"
            assert restored.json()[0]["available_quantity"] == "2"

            employee_dates = client.post(
                f"/api/1.0/leaves/employees/{job_code}/joining-date",
                headers=_auth(employee_id),
                json={"date_of_joining": "2026-03-01"},
            )
            assert employee_dates.status_code == 403
            joined = client.post(
                f"/api/1.0/leaves/employees/{job_code}/joining-date",
                headers=_auth(reviewer_id),
                json={"date_of_joining": "2026-02-01"},
            )
            assert joined.status_code == 200
            assert joined.json()["date_of_joining"] == "2026-02-01"
            empty = client.post(
                f"/api/1.0/leaves/employees/{job_code}/employment-dates",
                headers=_auth(reviewer_id),
                json={},
            )
            assert empty.status_code == 422
            token = f"phase13-{next(_CODES)}"
            payload = {
                "job_code": str(job_code),
                "type_code": "EL",
                "leave_year": YEAR,
                "quantity": "1.0000",
                "reason": "correction",
                "token": token,
                "credit_date": "2026-06-01",
            }
            first = client.post(
                "/api/1.0/leaves/adjustments",
                headers=_auth(reviewer_id),
                json=payload,
            )
            replay = client.post(
                "/api/1.0/leaves/adjustments",
                headers=_auth(reviewer_id),
                json=payload,
            )
            assert first.status_code == 200, first.text
            assert first.json()["status"] == "posted"
            assert replay.status_code == 200
            assert replay.json()["status"] == "replayed"
            assert replay.json()["leave_transaction_id"] == first.json()["leave_transaction_id"]
            denied_csv = client.get(
                "/api/1.0/leaves/reports/balances.csv",
                headers=_auth(outsider_id),
                params={"leave_year": YEAR},
            )
            csv_report = client.get(
                "/api/1.0/leaves/reports/balances.csv",
                headers=_auth(reviewer_id),
                params={"leave_year": YEAR},
            )
            assert denied_csv.status_code == 403
            assert "text/csv" not in denied_csv.headers["content-type"]
            assert csv_report.status_code == 200
            assert csv_report.headers["content-type"].startswith("text/csv")
            assert csv_report.text.startswith("job_code,")

            notice = sessions()
            try:
                outbox = nc_leave_outbox(
                    event_type="leave_approved",
                    idempotency_key=f"notice-{next(_CODES)}",
                    payload={"source": "proof"},
                    status="processed",
                )
                notice.add(outbox)
                notice.flush()
                own = nc_notification(
                    outbox_id=outbox.outbox_id,
                    recipient_user_id=employee_id,
                    notification_type="leave_approved",
                    title="Approved",
                    body="Your leave was approved",
                )
                theirs = nc_notification(
                    outbox_id=outbox.outbox_id,
                    recipient_user_id=other_id,
                    notification_type="leave_approved",
                    title="Approved",
                    body="Someone else's leave was approved",
                )
                notice.add_all((own, theirs))
                notice.commit()
                own_id = own.notification_id
                their_id = theirs.notification_id
            finally:
                notice.close()
            listed = client.get("/api/1.0/notifications", headers=_auth(employee_id))
            read = client.post(
                f"/api/1.0/notifications/{own_id}/read",
                headers=_auth(employee_id),
            )
            blocked = client.post(
                f"/api/1.0/notifications/{their_id}/read",
                headers=_auth(employee_id),
            )
            visible = {
                row["notification_id"]
                for row in listed.json()["notifications"]
            }
            assert str(own_id) in visible
            assert str(their_id) not in visible
            assert read.status_code == 200
            assert blocked.status_code == 404
    finally:
        app.dependency_overrides.clear()

    check = sessions()
    try:
        _require_database(check.connection(), TARGET_DATABASE)
        stored = check.get(nc_EmployeeDetails, job_code)
        assert stored.date_of_joining == date(2026, 2, 1)
        assert stored.last_working_date is None
        movements = check.execute(
            text(
                "SELECT count(*) FROM nc_leave_transaction "
                "WHERE idempotency_key = :key"
            ),
            {"key": f"hr-adjustment:{token}"},
        ).scalar_one()
        assert movements == 1
    finally:
        check.close()


# The newest revision a downgrade can pass through (20261207_30 cannot be undone).
LAST_REVERSIBLE = "20261207_29"


def _head_revision() -> str:
    """The single head of the migration chain (it moves as revisions are added)."""
    return ScriptDirectory.from_config(Config(os.path.join(ROOT, "alembic.ini"))).get_current_head()


def test_phase13_migration_proof_and_api():
    target_url = _target_url()
    state = _prepare_database(target_url)
    print(f"nucleus_phase13_migration {state}; recreated for a clean proof")
    engine = _engine(target_url)
    try:
        _migrate(engine, "head", downgrade=False)
        assert _version(engine) == _head_revision()
        _assert_new_schema(engine)
        _assert_seed(engine)

        _migrate(engine, "head", downgrade=False)
        assert _version(engine) == _head_revision()
        _assert_seed(engine)

        # 20261207_30 (payroll retirement) is irreversible by design: a downgrade
        # through it is refused and the database stays at head.
        with pytest.raises(pytest.fail.Exception, match="pre-cleanup backup"):
            _migrate(engine, LAST_REVERSIBLE, downgrade=True)
        assert _version(engine) == _head_revision()
    finally:
        engine.dispose()

    # The leave-schema downgrade proof runs from the last reversible revision.
    _prepare_database(target_url)
    engine = _engine(target_url)
    try:
        _migrate(engine, LAST_REVERSIBLE, downgrade=False)
        assert _version(engine) == LAST_REVERSIBLE

        _migrate(engine, "6653aefa3eac", downgrade=True)
        assert _version(engine) == "6653aefa3eac"
        _assert_legacy(engine)

        _migrate(engine, "head", downgrade=False)
        assert _version(engine) == _head_revision()
        _assert_new_schema(engine)
        _assert_seed(engine)
        _assert_api(engine)
    finally:
        engine.dispose()
