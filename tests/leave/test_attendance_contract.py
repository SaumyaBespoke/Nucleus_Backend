"""Approved-session read contract on nucleus_alembic_scratch.

PostgreSQL tests use ``postgres_db``. That fixture checks
``current_database()`` before the test writes. No attendance table is
created. The transaction is rolled back.
"""

import itertools
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_hr_reviewer, nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.user import nc_user
from services.leave.accrual_service import allocate_upfront
from services.leave.attendance_contract import (
    AttendanceContractError,
    AttendanceContractNotFound,
    approved_sessions,
)
from services.leave.decision_service import decide
from services.leave.request_service import cancel_request, submit_request

_CODES = itertools.count(340000)
YEAR = 2026
MONDAY = date(2026, 3, 2)
TUESDAY = date(2026, 3, 3)
WEDNESDAY = date(2026, 3, 4)
THURSDAY = date(2026, 3, 5)
FRIDAY = date(2026, 3, 6)
BEFORE = date(2026, 3, 1)
HALF = Decimal("0.5000")
SEVEN = Decimal("7.0000")


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (
        nc_leave_outbox,
        nc_notification,
        nc_leave_hr_reviewer,
        nc_company_holiday,
    ):
        model.__table__.create(connection, checkfirst=True)
    _policy(postgres_db)
    return postgres_db


def test_approved_full_day_is_two_half_day_sessions(db):
    employee = _employee(db)
    _credit(db, employee)
    submitted = _submit(db, employee, MONDAY, "full")
    _approve(db, employee, submitted.leave_request_code)

    sessions = _for(db, employee.job_code)
    assert [(row.leave_date, row.session, row.quantity) for row in sessions] == [
        (MONDAY, "first_half", HALF),
        (MONDAY, "second_half", HALF),
    ]
    assert {row.leave_request_code for row in sessions} == {submitted.leave_request_code}
    assert {row.leave_request_day_id for row in sessions} == {
        day.leave_request_day_id for day in submitted.sessions
    }
    assert all(row.type_code == "CL" for row in sessions)
    assert all(row.quantity == HALF for row in sessions)


def test_half_day_request_returns_only_that_session(db):
    employee = _employee(db)
    _credit(db, employee)
    submitted = _submit(db, employee, TUESDAY, "second_half")
    _approve(db, employee, submitted.leave_request_code)

    sessions = _for(db, employee.job_code)
    assert [(row.leave_date, row.session) for row in sessions] == [
        (TUESDAY, "second_half")
    ]
    assert sessions[0].quantity == HALF
    assert sessions[0].leave_request_day_id == submitted.sessions[0].leave_request_day_id


def test_partial_cancellation_keeps_the_remaining_half(db):
    employee = _employee(db)
    _credit(db, employee)
    submitted = _submit(db, employee, WEDNESDAY, "full")
    _approve(db, employee, submitted.leave_request_code)
    second = next(day for day in submitted.sessions if day.session == "second_half")
    first = next(day for day in submitted.sessions if day.session == "first_half")
    cancelled = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=[second.leave_request_day_id],
        reason="afternoon restored",
        as_of=BEFORE,
    )

    sessions = _for(db, employee.job_code)
    assert cancelled.status == "approved"
    assert [(row.leave_date, row.session) for row in sessions] == [
        (WEDNESDAY, "first_half")
    ]
    assert sessions[0].leave_request_day_id == first.leave_request_day_id
    assert second.leave_request_day_id not in {
        row.leave_request_day_id for row in sessions
    }


def test_pending_rejected_and_cancelled_leave_are_excluded(db):
    employee = _employee(db)
    other = _employee(db)
    _credit(db, employee)
    _credit(db, other)
    pending = _submit(db, other, TUESDAY, "first_half")
    rejected = _submit(db, other, THURSDAY, "full")
    decide(
        db,
        leave_request_code=rejected.leave_request_code,
        actor_user_id=other.reporting_manager_user_id,
        actor_kind="manager",
        decision="reject",
        reason="not approved",
    )
    cancelled = _submit(db, employee, FRIDAY, "full")
    _approve(db, employee, cancelled.leave_request_code)
    cancel_request(
        db,
        leave_request_code=cancelled.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=[day.leave_request_day_id for day in cancelled.sessions],
        reason="plans changed",
        as_of=BEFORE,
    )
    kept = _submit(db, employee, MONDAY, "full")
    _approve(db, employee, kept.leave_request_code)

    own = _for(db, employee.job_code)
    theirs = _for(db, other.job_code)
    both = approved_sessions(
        db,
        start_date=MONDAY,
        end_date=FRIDAY,
    )
    own_ids = {employee.job_code, other.job_code}
    assert [(row.leave_date, row.session) for row in own] == [
        (MONDAY, "first_half"),
        (MONDAY, "second_half"),
    ]
    assert theirs == ()
    assert {
        row.leave_request_code
        for row in both
        if row.job_code in own_ids
    } == {kept.leave_request_code}
    assert pending.leave_request_code not in {row.leave_request_code for row in both}
    assert rejected.leave_request_code not in {row.leave_request_code for row in both}
    monday = approved_sessions(db, job_code=employee.job_code, start_date=MONDAY, end_date=MONDAY)
    assert len(monday) == 2
    assert approved_sessions(
        db,
        job_code=employee.job_code,
        start_date=WEDNESDAY,
        end_date=WEDNESDAY,
    ) == ()
    with pytest.raises(AttendanceContractNotFound, match="employee does not exist"):
        approved_sessions(db, job_code=uuid.uuid4())
    with pytest.raises(AttendanceContractError, match="start_date"):
        approved_sessions(db, start_date=FRIDAY, end_date=MONDAY)


def _for(session, job_code):
    return approved_sessions(session, job_code=job_code)


def _approve(session, employee, leave_request_code) -> None:
    decide(
        session,
        leave_request_code=leave_request_code,
        actor_user_id=employee.reporting_manager_user_id,
        actor_kind="manager",
        decision="approve",
    )


def _submit(session, employee, day: date, portion: str):
    return submit_request(
        session,
        member_id=employee.user_id,
        type_code="CL",
        start_date=day,
        end_date=day,
        portion=portion,
        submitted_at=datetime(day.year, day.month, day.day, 9, 0, tzinfo=timezone.utc),
    )


def _credit(session, employee: nc_EmployeeDetails) -> None:
    employee.date_of_joining = date(YEAR, 1, 1)
    allocate_upfront(session, employee.job_code, YEAR, "CL")


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    manager = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Attend",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    employee.reporting_manager_user_id = manager.user_id
    return employee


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
        ("CL", SEVEN, "upfront", "year_start", False, None, 1),
        ("SL", SEVEN, "upfront", "year_start", False, None, 2),
        ("EL", Decimal("16.0000"), "monthly", "month_end", True, Decimal("30.0000"), 3),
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
