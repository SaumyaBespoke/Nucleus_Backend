"""Leave history, request detail, and approval-queue reads.

PostgreSQL tests use ``postgres_db``. That fixture checks
``current_database()`` before the test writes. The transaction is rolled
back. These reads do not commit.
"""

import itertools
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.user import nc_user
from services.leave.accrual_service import accrue_month
from services.leave.decision_service import DecisionError, decide, list_approvals
from services.leave.identity import EmployeeNotFound
from services.leave.request_service import (
    RequestError,
    RequestNotFound,
    cancel_request,
    get_own_request,
    list_own_requests,
    submit_request,
)

_CODES = itertools.count(360000)
YEAR = 2026
MONDAY = date(2026, 3, 2)
TUESDAY = date(2026, 3, 3)
BEFORE = date(2026, 3, 1)
HALF = Decimal("0.5000")
ONE = Decimal("1.0000")
SEVEN = Decimal("7.0000")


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


@pytest.fixture(autouse=True)
def open_policy(db):
    policy = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(YEAR, 1, 1),
        leave_year_start_month=1,
        leave_year_start_day=1,
        saturday_is_weekend=True,
        sunday_is_weekend=True,
        retroactive_window_days=7,
    )
    db.add(policy)
    db.flush()
    specs = (
        ("EL", Decimal("24.0000"), "monthly", "month_end", True, Decimal("30.0000"), 1),
    )
    for code, entitlement, method, timing, carry, cap, sort_order in specs:
        db.add(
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
    db.flush()


def test_own_history_is_scoped_filtered_and_ordered(db):
    owner, manager = _employee(db)
    other, _other_manager = _employee(db)
    idle, _idle_manager = _employee(db)
    for employee in (owner, other, idle):
        _credit(db, employee)
    monday = _submit(db, owner, MONDAY, "full")
    tuesday = _submit(db, owner, TUESDAY, "first_half")
    theirs = _submit(db, other, MONDAY, "full")
    calls = _watch(db)

    history = list_own_requests(db, member_id=owner.user_id)
    again = list_own_requests(db, member_id=owner.user_id)

    assert calls == []
    assert [row.leave_request_code for row in history] == [
        row.leave_request_code for row in again
    ]
    assert [row.leave_request_code for row in history] == [
        monday.leave_request_code,
        tuesday.leave_request_code,
    ]
    assert theirs.leave_request_code not in {row.leave_request_code for row in history}
    assert [row.session for row in history[0].sessions] == ["first_half", "second_half"]
    assert [row.quantity for row in history[0].sessions] == [HALF, HALF]
    assert [(row.session, row.quantity) for row in history[1].sessions] == [
        ("first_half", HALF)
    ]
    assert list_own_requests(db, member_id=idle.user_id) == ()
    assert list_own_requests(db, member_id=owner.user_id, leave_year=YEAR + 1) == ()
    pending = list_own_requests(db, member_id=owner.user_id, status="pending")
    assert {row.leave_request_code for row in pending} == {
        monday.leave_request_code,
        tuesday.leave_request_code,
    }
    decide(
        db,
        leave_request_code=monday.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="approve",
    )
    approved = list_own_requests(
        db, member_id=owner.user_id, leave_year=YEAR, status="approved"
    )
    still_pending = list_own_requests(db, member_id=owner.user_id, status="pending")
    assert [row.leave_request_code for row in approved] == [monday.leave_request_code]
    assert [row.leave_request_code for row in still_pending] == [tuesday.leave_request_code]
    with pytest.raises(RequestError, match="status"):
        list_own_requests(db, member_id=owner.user_id, status="closed")
    with pytest.raises(RequestError, match="leave_year"):
        list_own_requests(db, member_id=owner.user_id, leave_year=1999)
    stranger = _user(db)
    with pytest.raises(EmployeeNotFound):
        list_own_requests(db, member_id=stranger.user_id)


def test_request_detail_includes_sessions_actions_and_cancellations(db):
    owner, manager = _employee(db)
    _credit(db, owner)
    submitted = _submit(db, owner, MONDAY, "full")
    decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="approve",
    )
    second = next(day for day in submitted.sessions if day.session == "second_half")
    cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=owner.user_id,
        session_ids=[second.leave_request_day_id],
        reason="afternoon restored",
        as_of=BEFORE,
    )

    detail = get_own_request(
        db, member_id=owner.user_id, leave_request_code=submitted.leave_request_code
    )
    again = get_own_request(
        db, member_id=owner.user_id, leave_request_code=submitted.leave_request_code
    )

    assert detail.status == "approved"
    assert detail.job_code == owner.job_code
    assert detail.assigned_approver_user_id == manager.user_id
    assert [(row.session, row.blocks_calendar) for row in detail.sessions] == [
        ("first_half", True),
        ("second_half", False),
    ]
    assert [row.leave_request_action_id for row in detail.actions] == [
        row.leave_request_action_id for row in again.actions
    ]
    assert {row.action_type for row in detail.actions} == {"submit", "approve"}
    assert len(detail.cancellations) == 1
    cancellation = detail.cancellations[0]
    assert cancellation.actor_kind == "employee"
    assert cancellation.reason == "afternoon restored"
    assert [(row.session, row.quantity) for row in cancellation.sessions] == [
        ("second_half", HALF)
    ]
    assert detail.total_quantity == ONE


def test_another_employees_request_is_not_found(db):
    owner, _manager = _employee(db)
    other, _other_manager = _employee(db)
    _credit(db, owner)
    submitted = _submit(db, owner, MONDAY, "full")

    with pytest.raises(RequestNotFound, match="leave request does not exist") as missing:
        get_own_request(
            db, member_id=other.user_id, leave_request_code=submitted.leave_request_code
        )
    with pytest.raises(RequestNotFound, match="leave request does not exist") as unknown:
        get_own_request(db, member_id=owner.user_id, leave_request_code=uuid.uuid4())

    assert missing.value.status_code == 404
    assert unknown.value.status_code == 404
    own = get_own_request(
        db, member_id=owner.user_id, leave_request_code=submitted.leave_request_code
    )
    assert own.leave_request_code == submitted.leave_request_code
    assert len(own.sessions) == 2
    assert {row.action_type for row in own.actions} == {"submit"}
    assert own.cancellations == ()


def test_approval_queue_uses_the_snapshotted_approver(db):
    first, first_manager = _employee(db)
    second, _second_manager = _employee(db)
    second.reporting_manager_user_id = first_manager.user_id
    third, third_manager = _employee(db)
    first.first_name, first.last_name = "Aarav", "Sharma"
    second.full_name = "Diya Patel"
    for employee in (first, second, third):
        _credit(db, employee)
    first_monday = _submit(db, first, MONDAY, "full")
    first_tuesday = _submit(db, first, TUESDAY, "first_half")
    second_monday = _submit(db, second, MONDAY, "full")
    third_monday = _submit(db, third, MONDAY, "full")
    monday_codes = sorted(
        (first_monday.leave_request_code, second_monday.leave_request_code)
    )

    queue = list_approvals(db, actor_user_id=first_manager.user_id)
    again = list_approvals(db, actor_user_id=first_manager.user_id)

    assert [row.leave_request_code for row in queue] == [
        row.leave_request_code for row in again
    ]
    assert [row.leave_request_code for row in queue] == [
        *monday_codes,
        first_tuesday.leave_request_code,
    ]
    assert all(row.status == "pending" for row in queue)
    assert all(row.assigned_approver_user_id == first_manager.user_id for row in queue)
    # QA #15: the approver sees who asked (full_name, else first + last name).
    names = {row.leave_request_code: row.employee_name for row in queue}
    assert names[first_monday.leave_request_code] == "Aarav Sharma"
    assert names[first_tuesday.leave_request_code] == "Aarav Sharma"
    assert names[second_monday.leave_request_code] == "Diya Patel"
    assert third_monday.leave_request_code not in {
        row.leave_request_code for row in queue
    }
    assert [row.leave_request_code for row in list_approvals(
        db, actor_user_id=third_manager.user_id
    )] == [third_monday.leave_request_code]
    assert list_approvals(db, actor_user_id=_user(db).user_id) == ()
    decide(
        db,
        leave_request_code=first_monday.leave_request_code,
        actor_user_id=first_manager.user_id,
        actor_kind="manager",
        decision="approve",
    )
    pending = list_approvals(db, actor_user_id=first_manager.user_id)
    approved = list_approvals(
        db, actor_user_id=first_manager.user_id, status="approved"
    )
    assert first_monday.leave_request_code not in {
        row.leave_request_code for row in pending
    }
    assert [row.leave_request_code for row in approved] == [
        first_monday.leave_request_code
    ]
    assert [row.session for row in approved[0].sessions] == ["first_half", "second_half"]
    first.reporting_manager_user_id = third_manager.user_id
    moved = list_approvals(db, actor_user_id=third_manager.user_id)
    kept = list_approvals(db, actor_user_id=first_manager.user_id, status="pending")
    assert first_tuesday.leave_request_code not in {
        row.leave_request_code for row in moved
    }
    assert first_tuesday.leave_request_code in {row.leave_request_code for row in kept}
    with pytest.raises(DecisionError, match="status"):
        list_approvals(db, actor_user_id=first_manager.user_id, status="closed")


def _watch(session) -> list[str]:
    calls: list[str] = []
    commit = session.commit

    def _commit(*args, **kwargs):
        calls.append("commit")
        return commit(*args, **kwargs)

    session.commit = _commit
    return calls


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


def _employee(session) -> tuple[nc_EmployeeDetails, nc_user]:
    user = _user(session)
    manager = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Read",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    employee.reporting_manager_user_id = manager.user_id
    return employee, manager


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
