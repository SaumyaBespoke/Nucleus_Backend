"""HR leave reports on nucleus_alembic_scratch.

PostgreSQL tests use ``postgres_db``. That fixture checks
``current_database()`` before the test writes. The transaction is rolled
back. Reports do not commit.
"""

import csv
import io
import itertools
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from models.employeeDetails import nc_EmployeeDetails
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.user import nc_user
from services.leave.accrual_service import accrue_month
from services.leave.decision_service import decide
from services.leave.report_service import (
    ReportError,
    ReportForbidden,
    ReportNotFound,
    balance_report,
    balance_report_csv,
    ledger_report,
    ledger_report_csv,
    request_report,
    request_report_csv,
    request_report_with_identity,
)
from services.leave.request_service import submit_request

_CODES = itertools.count(330000)
YEAR = 2026
MONDAY = date(2026, 3, 2)
TUESDAY = date(2026, 3, 3)
SEVEN = Decimal("7.0000")
SIX = Decimal("6.0000")
SIX_HALF = Decimal("6.5000")
ONE = Decimal("1.0000")
HALF = Decimal("0.5000")
ZERO = Decimal("0.0000")


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (
        nc_leave_outbox,
        nc_notification,
            nc_company_holiday,
    ):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


def test_balance_and_request_reports_match_posted_leave(db):
    reviewer = _reviewer(db)
    approved = _employee(db)
    pending = _employee(db)
    approved.full_name = "Approved Employee"
    pending.full_name = "Pending Employee"
    _credit(db, approved)
    _credit(db, pending)
    approved_request = _submit(db, approved, MONDAY, "full")
    pending_request = _submit(db, pending, TUESDAY, "first_half")
    decide(
        db,
        leave_request_code=approved_request.leave_request_code,
        actor_user_id=approved.reporting_manager_user_id,
        actor_kind="manager",
        decision="approve",
    )
    owned = {approved.job_code, pending.job_code}

    balances = [
        row
        for row in balance_report(db, actor_user_id=reviewer.user_id, leave_year=YEAR)
        if row.job_code in owned
    ]
    by_employee = {row.job_code: row for row in balances}
    assert set(by_employee) == owned
    assert by_employee[approved.job_code].employee_name == "Approved Employee"
    assert by_employee[pending.job_code].employee_name == "Pending Employee"
    assert by_employee[approved.job_code].type_code == "EL"
    assert by_employee[approved.job_code].display_name == "EL leave"
    assert by_employee[approved.job_code].credited_quantity == Decimal("2.0000")
    assert by_employee[approved.job_code].accrued_quantity == Decimal("2.0000")
    assert by_employee[approved.job_code].reserved_quantity == ZERO
    assert by_employee[approved.job_code].used_quantity == ONE
    assert by_employee[approved.job_code].available_quantity == ONE
    assert by_employee[pending.job_code].reserved_quantity == HALF
    assert by_employee[pending.job_code].used_quantity == ZERO
    assert by_employee[pending.job_code].available_quantity == Decimal("1.5000")
    with pytest.raises(ReportError, match="must be EL"):
        balance_report(
            db,
            actor_user_id=reviewer.user_id,
            leave_year=YEAR,
            type_code="SL",
        )
    assert [
        row
        for row in balance_report(
            db, actor_user_id=reviewer.user_id, leave_year=YEAR + 1
        )
        if row.job_code in owned
    ] == []

    requests = [
        row
        for row in request_report(db, actor_user_id=reviewer.user_id, leave_year=YEAR)
        if row.job_code in owned
    ]
    by_request = {row.leave_request_code: row for row in requests}
    assert by_request[approved_request.leave_request_code].status == "approved"
    assert by_request[approved_request.leave_request_code].total_quantity == ONE
    assert by_request[approved_request.leave_request_code].routed_to == "manager"
    assert by_request[pending_request.leave_request_code].status == "pending"
    assert by_request[pending_request.leave_request_code].total_quantity == HALF
    pending_only = request_report(
        db,
        actor_user_id=reviewer.user_id,
        leave_year=YEAR,
        status="pending",
    )
    assert pending_request.leave_request_code in {
        row.leave_request_code for row in pending_only
    }
    assert approved_request.leave_request_code not in {
        row.leave_request_code for row in pending_only
    }


def test_ledger_report_lists_posted_lines_without_changing_them(db):
    reviewer = _reviewer(db)
    employee = _employee(db)
    _credit(db, employee)
    submitted = _submit(db, employee, MONDAY, "full")
    decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.reporting_manager_user_id,
        actor_kind="manager",
        decision="approve",
    )
    before = _ledger_count(db, employee.job_code)
    calls = _watch(db)

    lines = ledger_report(
        db,
        actor_user_id=reviewer.user_id,
        job_code=employee.job_code,
        leave_year=YEAR,
    )
    again = ledger_report(
        db,
        actor_user_id=reviewer.user_id,
        job_code=employee.job_code,
        leave_year=YEAR,
    )

    assert calls == []
    assert [line.leave_transaction_id for line in lines] == [
        line.leave_transaction_id for line in again
    ]
    assert sorted(line.entry_type for line in lines) == [
        "monthly_accrual",
        "reservation",
        "reservation",
        "usage",
        "usage",
    ]
    assert sum(line.credited_delta for line in lines) == Decimal("2.0000")
    assert sum(line.used_delta for line in lines) == ONE
    assert len({line.idempotency_key for line in lines}) == len(lines)
    assert _ledger_count(db, employee.job_code) == before
    with pytest.raises(ReportNotFound, match="employee does not exist"):
        ledger_report(
            db,
            actor_user_id=reviewer.user_id,
            job_code=uuid.uuid4(),
            leave_year=YEAR,
        )


def test_reports_reject_a_non_reviewer(db):
    reviewer = _reviewer(db)
    inactive = _reviewer(db, active=False)
    outsider = _user(db)
    outsider.accessLevel = 3
    employee = _employee(db)
    _credit(db, employee)
    db.flush()

    for actor in (outsider, inactive):
        with pytest.raises(ReportForbidden, match="HR Admin access is required"):
            balance_report(db, actor_user_id=actor.user_id, leave_year=YEAR)
        with pytest.raises(ReportForbidden, match="HR Admin access is required"):
            request_report(db, actor_user_id=actor.user_id, leave_year=YEAR)
        with pytest.raises(ReportForbidden, match="HR Admin access is required"):
            ledger_report(
                db,
                actor_user_id=actor.user_id,
                job_code=employee.job_code,
                leave_year=YEAR,
            )
        with pytest.raises(ReportForbidden, match="HR Admin access is required"):
            balance_report_csv(db, actor_user_id=actor.user_id, leave_year=YEAR)

    visible = balance_report(db, actor_user_id=reviewer.user_id, leave_year=YEAR)
    assert employee.job_code in {row.job_code for row in visible}
    with pytest.raises(ReportError, match="leave_year"):
        balance_report(db, actor_user_id=reviewer.user_id, leave_year=1999)
    with pytest.raises(ReportError, match="type_code"):
        balance_report(
            db,
            actor_user_id=reviewer.user_id,
            leave_year=YEAR,
            type_code="AL",
        )
    with pytest.raises(ReportError, match="status"):
        request_report(
            db,
            actor_user_id=reviewer.user_id,
            leave_year=YEAR,
            status="closed",
        )


def test_csv_exports_the_same_report_rows(db):
    reviewer = _reviewer(db)
    employee = _employee(db)
    employee.full_name = "CSV Report Employee"
    _credit(db, employee)
    submitted = _submit(db, employee, MONDAY, "full")
    decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.reporting_manager_user_id,
        actor_kind="manager",
        decision="approve",
    )

    balance_text = balance_report_csv(
        db,
        actor_user_id=reviewer.user_id,
        leave_year=YEAR,
        type_code="EL",
    )
    request_text = request_report_csv(
        db,
        actor_user_id=reviewer.user_id,
        leave_year=YEAR,
        status="approved",
    )
    ledger_text = ledger_report_csv(
        db,
        actor_user_id=reviewer.user_id,
        job_code=employee.job_code,
        leave_year=YEAR,
    )

    balance_rows = _parsed(balance_text)
    request_rows = _parsed(request_text)
    ledger_rows = _parsed(ledger_text)
    assert balance_rows[0][0] == "job_code"
    assert balance_rows[0][-1] == "available_quantity"
    balance = _row_by(balance_rows, "job_code", str(employee.job_code))
    assert "employee_name" in balance_rows[0]
    assert balance_rows[1]["employee_name"] == "CSV Report Employee"
    assert balance["credited_quantity"] == "2"
    assert balance["used_quantity"] == "1"
    assert balance["available_quantity"] == "1"
    assert balance["type_code"] == "EL"
    request = _row_by(request_rows, "leave_request_code", str(submitted.leave_request_code))
    assert request["status"] == "approved"
    assert request["total_quantity"] == "1"
    assert request["is_hr_exception"] == "false"
    assert sorted(row["entry_type"] for row in ledger_rows[1:]) == [
        "monthly_accrual",
        "reservation",
        "reservation",
        "usage",
        "usage",
    ]
    accrued = next(row for row in ledger_rows[1:] if row["entry_type"] == "monthly_accrual")
    assert accrued["credited_delta"] == "2"


def _parsed(text: str) -> list[dict[str, str] | list[str]]:
    rows = list(csv.reader(io.StringIO(text)))
    header, *body = rows
    parsed: list[dict[str, str] | list[str]] = [header]
    parsed.extend(dict(zip(header, row)) for row in body)
    return parsed


def _row_by(rows, column: str, value: str) -> dict[str, str]:
    found = [row for row in rows[1:] if row[column] == value]
    assert len(found) == 1
    return found[0]


def _watch(session) -> list[str]:
    calls: list[str] = []
    commit = session.commit
    rollback = session.rollback

    def _commit(*args, **kwargs):
        calls.append("commit")
        return commit(*args, **kwargs)

    def _rollback(*args, **kwargs):
        calls.append("rollback")
        return rollback(*args, **kwargs)

    session.commit = _commit
    session.rollback = _rollback
    return calls


def _ledger_count(session, job_code) -> int:
    return session.scalar(
        select(func.count())
        .select_from(nc_leave_transaction)
        .where(nc_leave_transaction.job_code == job_code)
    )


def _submit(session, employee, day: date, portion: str):
    return submit_request(
        session,
        member_id=employee.user_id,
        type_code="EL",
        start_date=day,
        end_date=day,
        portion=portion,
        submitted_at=datetime(day.year, day.month, day.day, 9, 0, tzinfo=timezone.utc),
    )


def _credit(session, employee: nc_EmployeeDetails) -> None:
    employee.date_of_joining = date(YEAR, 1, 1)
    accrue_month(session, employee.job_code, date(YEAR, 1, 31), as_of=date(YEAR, 1, 31))


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    manager = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Report",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    employee.reporting_manager_user_id = manager.user_id
    return employee


def _reviewer(session, *, active: bool = True) -> nc_user:
    user = _user(session)
    user.accessLevel = 5 if active else 1
    session.flush()
    return user


def _user(session) -> nc_user:
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=1,
        status=1,
        deleted=False,
    )
    session.add(user)
    session.flush()
    return user


def _policy(session) -> None:
    policy = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(YEAR, 1, 1),
        leave_year_start_month=1,
        leave_year_start_day=1,
        saturday_is_weekend=True,
        sunday_is_weekend=True,
        retroactive_window_days=7,
    )
    session.add(policy)
    session.flush()
    specs = (
        ("EL", Decimal("24.0000"), "monthly", "month_end", True, Decimal("30.0000"), 1),
    )
    for code, entitlement, method, timing, carry, cap, sort_order in specs:
        session.add(
            nc_leave_type(
                leave_policy_id=policy.leave_policy_id,
                type_code=code,
                display_name=f"{code} leave",
                annual_entitlement=entitlement,
                credit_method=method,
                prorate_for_new_joiner=True,
                credit_timing=timing,
                allow_carry_forward=carry,
                carry_forward_cap=cap,
                expires_at_leave_year_end=True,
                is_paid=True,
                sort_order=sort_order,
            )
        )
    session.flush()


@pytest.fixture(autouse=True)
def open_policy(db):
    _policy(db)


def test_hr_request_report_includes_employee_identity(db):
    reviewer = _reviewer(db)
    employee = _employee(db)
    employee.full_name = "Report Employee"
    employee_user = db.get(nc_user, employee.user_id)
    employee_user.emailID = "report.employee@example.test"
    _credit(db, employee)
    request = _submit(db, employee, MONDAY, "full")

    rows = request_report_with_identity(
        db,
        actor_user_id=reviewer.user_id,
        leave_year=YEAR,
        status="pending",
    )

    matching = [
        row for row in rows
        if row.request.leave_request_code == request.leave_request_code
    ]
    assert len(matching) == 1
    assert matching[0].employee_name == "Report Employee"
    assert matching[0].employee_email == "report.employee@example.test"
    assert matching[0].employee_code == employee.employee_code
    assert matching[0].request.status == "pending"
