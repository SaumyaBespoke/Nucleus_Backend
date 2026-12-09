"""Leave cancellation on nucleus_alembic_scratch.

PostgreSQL tests use ``postgres_db`` except the concurrency test, which
commits through ``postgres_engine`` and deletes only the rows it inserted.
Both check ``current_database()`` before writing.
"""

import itertools
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from models.leave_encashment import nc_leave_accrual_assessment
from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_notification import (
    nc_leave_outbox,
    nc_notification,
)
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import (
    nc_leave_cancellation,
    nc_leave_cancellation_day,
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from models.user import nc_user
from services.leave.accrual_service import accrue_month
from services.leave.decision_service import decide
from services.leave.ledger import LedgerPost, post_transaction
from services.leave.request_service import (
    RequestConflict,
    RequestError,
    RequestForbidden,
    cancel_hr,
    cancel_request,
    submit_request,
)

_CODES = itertools.count(210000)
ZERO = Decimal("0.0000")
HALF = Decimal("0.5000")
QUARTER = Decimal("0.2500")
ONE = Decimal("1.0000")
SEVEN = Decimal("7.0000")
SIX = Decimal("6.0000")
SIX_HALF = Decimal("6.5000")
SIXTEEN = Decimal("16.0000")
YEAR = 2026
MONDAY = date(2026, 3, 2)
TUESDAY = date(2026, 3, 3)
BEFORE = date(2026, 11, 13)
FUTURE = date(2026, 12, 1)
AFTER = date(2026, 12, 2)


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
    for name in (
        "nc_leave_outbox",
        "nc_notification",
        "nc_company_holiday",
    ):
        schemas = postgres_db.execute(
            text(
                "SELECT n.nspname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = :name"
            ),
            {"name": name},
        ).scalars().all()
        assert schemas == ["leave_ledger_it"]
    return postgres_db


def _at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 9, 0, tzinfo=timezone.utc)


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


def _employee(session, user: nc_user | None = None) -> nc_EmployeeDetails:
    owner = user if user is not None else _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=owner.user_id,
        first_name="Cancel",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    return employee


def _policy(session) -> nc_leave_policy:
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
    return policy


def _reviewer(session, *, active: bool = True, access_level: int = 1) -> nc_user:
    user = _user(session, access_level=5 if active else access_level)
    session.flush()
    return user


def _credit(session, employee: nc_EmployeeDetails) -> None:
    employee.date_of_joining = date(YEAR, 1, 1)
    accrue_month(session, employee.job_code, date(YEAR, 1, 31), as_of=date(YEAR, 1, 31))


def _submit(session, employee, manager: nc_user | None = None, **overrides):
    if manager is not None:
        employee.reporting_manager_user_id = manager.user_id
    values = {
        "member_id": employee.user_id,
        "type_code": "EL",
        "start_date": MONDAY,
        "end_date": MONDAY,
        "portion": "full",
        "submitted_at": _at(MONDAY),
    }
    values.update(overrides)
    return submit_request(session, **values)


def _office(session, *, manager: bool, start: date = MONDAY):
    _policy(session)
    employee = _employee(session)
    approver = _user(session) if manager else None
    reviewer = None if manager else _reviewer(session)
    _credit(session, employee)
    result = _submit(
        session,
        employee,
        approver,
        start_date=start,
        end_date=start,
        submitted_at=_at(start),
    )
    return employee, approver, reviewer, result


def _approve(session, submitted, manager: nc_user) -> None:
    decide(
        session,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="approve",
    )


def _session(submitted, name: str):
    return next(item for item in submitted.sessions if item.session == name)


def _all_ids(submitted) -> list:
    return [item.leave_request_day_id for item in submitted.sessions]


def _balance(session, job_code) -> nc_leave_balance:
    balance = session.scalars(
        select(nc_leave_balance).where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == "EL",
            nc_leave_balance.leave_year == YEAR,
        )
    ).one()
    session.refresh(balance)
    return balance


def _bucket(session, job_code) -> nc_leave_balance_bucket:
    bucket = session.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.job_code == job_code,
            nc_leave_balance_bucket.type_code == "EL",
        )
    ).one()
    session.refresh(bucket)
    return bucket


def _allocations(session, job_code) -> list[nc_leave_allocation]:
    day_ids = select(nc_leave_request_day.leave_request_day_id).where(
        nc_leave_request_day.job_code == job_code
    )
    return list(
        session.scalars(
            select(nc_leave_allocation).where(
                nc_leave_allocation.leave_request_day_id.in_(day_ids)
            )
        ).all()
    )


def _signature(session, job_code):
    return sorted(
        (row.leave_allocation_id, row.leave_balance_bucket_id, row.quantity)
        for row in _allocations(session, job_code)
    )


def _movements(session, job_code, entry_type: str) -> list[nc_leave_transaction]:
    return list(
        session.scalars(
            select(nc_leave_transaction).where(
                nc_leave_transaction.job_code == job_code,
                nc_leave_transaction.entry_type == entry_type,
            )
        ).all()
    )


def _events(session, job_code, event_type: str) -> list[nc_leave_outbox]:
    return list(
        session.scalars(
            select(nc_leave_outbox).where(
                nc_leave_outbox.job_code == job_code,
                nc_leave_outbox.event_type == event_type,
            )
        ).all()
    )


def _days(session, request_code) -> list[nc_leave_request_day]:
    return list(
        session.scalars(
            select(nc_leave_request_day)
            .where(nc_leave_request_day.leave_request_code == request_code)
            .order_by(nc_leave_request_day.leave_date, nc_leave_request_day.session)
        ).all()
    )


def _cancellations(session, request_code) -> list[nc_leave_cancellation]:
    return list(
        session.scalars(
            select(nc_leave_cancellation).where(
                nc_leave_cancellation.leave_request_code == request_code
            )
        ).all()
    )


def _actions(session, request_code, action_type: str) -> list[nc_leave_request_action]:
    return list(
        session.scalars(
            select(nc_leave_request_action).where(
                nc_leave_request_action.leave_request_code == request_code,
                nc_leave_request_action.action_type == action_type,
            )
        ).all()
    )


def _guard(session):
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
    return calls, commit, rollback


def test_employee_cancels_a_pending_request(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    before = _signature(db, employee.job_code)
    calls, commit, rollback = _guard(db)
    try:
        result = cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=_all_ids(submitted),
            reason="plans changed",
            as_of=MONDAY,
        )
        assert calls == []
    finally:
        db.commit = commit
        db.rollback = rollback

    assert result.status == "cancelled"
    assert result.actor_kind == "employee"
    assert result.is_after_start is True
    assert {item.session for item in result.sessions} == {"first_half", "second_half"}
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "cancelled"
    assert len(_actions(db, submitted.leave_request_code, "submit")) == 1
    assert _signature(db, employee.job_code) == before
    assert all(
        day.blocks_calendar is False for day in _days(db, submitted.leave_request_code)
    )
    event = _events(db, employee.job_code, "leave_cancelled")
    assert len(event) == 1
    assert event[0].idempotency_key == f"leave_cancelled:{result.leave_cancellation_id}"
    assert event[0].payload["recipient_user_ids"] == [
        str(employee.user_id),
        str(manager.user_id),
    ]
    assert (
        db.scalars(
            select(nc_notification).where(
                nc_notification.leave_request_code == submitted.leave_request_code
            )
        ).all()
        == []
    )


def test_employee_pending_cancellation_on_or_after_start_records_the_date(db):
    """Pending leave can still be withdrawn on its (last) day; the date is recorded."""
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    result = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=_all_ids(submitted),
        reason="pending on the start date",
        as_of=MONDAY,
    )

    assert result.status == "cancelled"
    assert result.actor_kind == "employee"
    assert result.is_after_start is True
    stored = db.scalars(
        select(nc_leave_cancellation).where(
            nc_leave_cancellation.leave_cancellation_id == result.leave_cancellation_id
        )
    ).one()
    assert stored.actor_kind == "employee"
    assert stored.is_after_start is True
    assert _balance(db, employee.job_code).reserved_quantity == ZERO


def test_employee_cannot_cancel_pending_leave_whose_dates_have_passed(db):
    """QA TC-032: a past (historical) request is not silently withdrawn by the employee."""
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    before = _signature(db, employee.job_code)
    with pytest.raises(RequestForbidden, match="dates have already passed"):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=_all_ids(submitted),
            reason="pending after the leave date",
            as_of=AFTER,
        )
    assert _signature(db, employee.job_code) == before


def test_pending_cancellation_releases_the_reserved_quantity(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    before = _signature(db, employee.job_code)
    result = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=_all_ids(submitted),
        reason="plans changed",
        as_of=MONDAY,
    )

    releases = _movements(db, employee.job_code, "reservation_release")
    assert {row.idempotency_key for row in releases} == {
        f"release-reserved:{result.leave_cancellation_id}:{allocation_id}"
        for allocation_id, _bucket_id, _quantity in before
    }
    assert sum(row.reserved_delta for row in releases) == -ONE
    assert all(
        row.expired_delta == ZERO and row.used_delta == ZERO for row in releases
    )
    assert {row.leave_balance_bucket_id for row in releases} == {
        bucket_id for _allocation_id, bucket_id, _quantity in before
    }
    balance = _balance(db, employee.job_code)
    bucket = _bucket(db, employee.job_code)
    assert balance.reserved_quantity == ZERO
    assert balance.used_quantity == ZERO
    assert balance.available_quantity == Decimal("2.0000")
    assert bucket.reserved_quantity == ZERO
    assert bucket.used_quantity == ZERO
    assert len(_movements(db, employee.job_code, "reservation")) == len(before)


def test_employee_cancels_one_session_of_a_pending_full_day(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    first = _session(submitted, "first_half")
    second = _session(submitted, "second_half")
    result = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=[first.leave_request_day_id],
        reason="keep the afternoon",
        as_of=MONDAY,
    )

    assert result.status == "pending"
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "pending"
    days = {day.session: day.blocks_calendar for day in _days(db, submitted.leave_request_code)}
    assert days == {"first_half": False, "second_half": True}
    releases = _movements(db, employee.job_code, "reservation_release")
    assert {row.leave_request_day_id for row in releases} == {first.leave_request_day_id}
    assert sum(row.reserved_delta for row in releases) == -HALF
    balance = _balance(db, employee.job_code)
    assert balance.reserved_quantity == HALF
    assert balance.used_quantity == ZERO
    assert balance.available_quantity == Decimal("1.5000")
    assert second.leave_request_day_id not in {row.leave_request_day_id for row in releases}


def test_employee_cancels_an_approved_request_before_the_start_date(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    before = _signature(db, employee.job_code)
    _approve(db, submitted, manager)
    result = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=_all_ids(submitted),
        reason="no longer travelling",
        as_of=BEFORE,
    )

    assert result.status == "cancelled"
    assert result.is_after_start is False
    restorations = _movements(db, employee.job_code, "restoration")
    assert {row.idempotency_key for row in restorations} == {
        f"restore-used:{result.leave_cancellation_id}:{allocation_id}"
        for allocation_id, _bucket_id, _quantity in before
    }
    assert sum(row.used_delta for row in restorations) == -ONE
    assert all(
        row.expired_delta == ZERO and row.reserved_delta == ZERO for row in restorations
    )
    balance = _balance(db, employee.job_code)
    assert balance.used_quantity == ZERO
    assert balance.reserved_quantity == ZERO
    assert balance.available_quantity == Decimal("2.0000")
    assert _signature(db, employee.job_code) == before
    assert len(_movements(db, employee.job_code, "usage")) == len(before)
    assert len(_actions(db, submitted.leave_request_code, "approve")) == 1


def test_employee_cancellation_on_the_start_date_is_refused(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    _approve(db, submitted, manager)
    with pytest.raises(RequestForbidden, match="on or after the start date"):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=_all_ids(submitted),
            reason="same day",
            as_of=FUTURE,
        )
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "approved"
    assert _cancellations(db, submitted.leave_request_code) == []
    assert _movements(db, employee.job_code, "restoration") == []
    assert all(day.blocks_calendar is True for day in _days(db, submitted.leave_request_code))
    assert _balance(db, employee.job_code).used_quantity == ONE


def test_employee_cancellation_after_the_start_date_is_refused(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    _approve(db, submitted, manager)
    with pytest.raises(RequestForbidden, match="on or after the start date"):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=_all_ids(submitted),
            reason="too late",
            as_of=AFTER,
        )
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "approved"
    assert _balance(db, employee.job_code).used_quantity == ONE


def test_hr_can_cancel_approved_leave_on_or_after_the_start_date(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    reviewer = _reviewer(db)
    _approve(db, submitted, manager)
    result = cancel_hr(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=reviewer.user_id,
        session_ids=_all_ids(submitted),
        reason="employee already worked",
        as_of=FUTURE,
    )

    assert result.status == "cancelled"
    assert result.actor_kind == "hr"
    assert result.is_after_start is True
    stored = db.scalars(
        select(nc_leave_cancellation).where(
            nc_leave_cancellation.leave_cancellation_id == result.leave_cancellation_id
        )
    ).one()
    assert stored.reason == "employee already worked"
    assert stored.is_after_start is True
    balance = _balance(db, employee.job_code)
    assert balance.used_quantity == ZERO
    assert balance.available_quantity == Decimal("2.0000")
    assert sum(
        row.used_delta for row in _movements(db, employee.job_code, "restoration")
    ) == -ONE


def test_hr_cancellation_before_the_start_date_records_is_after_start_false(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    reviewer = _reviewer(db)
    _approve(db, submitted, manager)
    result = cancel_hr(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=reviewer.user_id,
        session_ids=_all_ids(submitted),
        reason="approved leave has not started",
        as_of=BEFORE,
    )

    assert result.status == "cancelled"
    assert result.actor_kind == "hr"
    assert result.is_after_start is False
    stored = db.scalars(
        select(nc_leave_cancellation).where(
            nc_leave_cancellation.leave_cancellation_id == result.leave_cancellation_id
        )
    ).one()
    assert stored.actor_kind == "hr"
    assert stored.is_after_start is False
    assert _balance(db, employee.job_code).used_quantity == ZERO


def test_hr_exceptional_cancellation_without_a_reason_is_rejected(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    reviewer = _reviewer(db)
    _approve(db, submitted, manager)
    with pytest.raises(RequestError, match="reason is required"):
        cancel_hr(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=reviewer.user_id,
            session_ids=_all_ids(submitted),
            reason="  ",
            as_of=AFTER,
        )
    assert _cancellations(db, submitted.leave_request_code) == []
    assert _balance(db, employee.job_code).used_quantity == ONE


def test_partial_approved_cancellation_restores_only_the_selected_quantity(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    _approve(db, submitted, manager)
    first = _session(submitted, "first_half")
    second = _session(submitted, "second_half")
    before = _signature(db, employee.job_code)
    result = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=[first.leave_request_day_id],
        reason="morning only",
        as_of=BEFORE,
    )

    assert result.status == "approved"
    restorations = _movements(db, employee.job_code, "restoration")
    assert {row.leave_request_day_id for row in restorations} == {first.leave_request_day_id}
    assert sum(row.used_delta for row in restorations) == -HALF
    days = {day.session: day.blocks_calendar for day in _days(db, submitted.leave_request_code)}
    assert days == {"first_half": False, "second_half": True}
    balance = _balance(db, employee.job_code)
    bucket = _bucket(db, employee.job_code)
    assert balance.used_quantity == HALF
    assert balance.available_quantity == Decimal("1.5000")
    assert bucket.used_quantity == HALF
    assert _signature(db, employee.job_code) == before
    assert second.leave_request_day_id not in {
        row.leave_request_day_id for row in restorations
    }


def test_full_cancellation_sets_the_header_to_cancelled(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    result = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=_all_ids(submitted),
        reason="withdrawn",
        as_of=MONDAY,
    )
    assert result.status == "cancelled"
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "cancelled"


def test_partial_cancellation_leaves_the_header_status(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    first = _session(submitted, "first_half")
    result = cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=[first.leave_request_day_id],
        reason="one session",
        as_of=MONDAY,
    )
    assert result.status == "pending"
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "pending"


def test_duplicate_session_ids_are_rejected(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    day_id = _session(submitted, "first_half").leave_request_day_id
    with pytest.raises(RequestError, match="duplicated"):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=[day_id, day_id],
            reason="twice",
            as_of=MONDAY,
        )
    assert _cancellations(db, submitted.leave_request_code) == []
    assert _balance(db, employee.job_code).reserved_quantity == ONE


def test_a_session_from_another_request_is_rejected(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    other = _submit(
        db,
        employee,
        manager,
        start_date=TUESDAY,
        end_date=TUESDAY,
        submitted_at=_at(TUESDAY),
    )
    foreign_id = other.sessions[0].leave_request_day_id
    with pytest.raises(RequestError, match="does not belong to this request"):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=[foreign_id],
            reason="wrong request",
            as_of=MONDAY,
        )
    assert _cancellations(db, submitted.leave_request_code) == []
    assert all(day.blocks_calendar is True for day in _days(db, submitted.leave_request_code))
    assert all(day.blocks_calendar is True for day in _days(db, other.leave_request_code))


def test_an_already_cancelled_session_cannot_be_cancelled_again(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    day_id = _session(submitted, "first_half").leave_request_day_id
    cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=[day_id],
        reason="first time",
        as_of=MONDAY,
    )
    with pytest.raises(RequestConflict, match="already cancelled"):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=[day_id],
            reason="again",
            as_of=MONDAY,
        )
    assert len(_cancellations(db, submitted.leave_request_code)) == 1
    assert len(_movements(db, employee.job_code, "reservation_release")) == 1
    assert _balance(db, employee.job_code).reserved_quantity == HALF


def test_replaying_a_cancellation_does_not_restore_balance_twice(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    _approve(db, submitted, manager)
    session_ids = _all_ids(submitted)
    cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=session_ids,
        reason="withdraw",
        as_of=BEFORE,
    )
    movement_ids = {
        row.leave_transaction_id
        for row in _movements(db, employee.job_code, "restoration")
    }
    with pytest.raises(RequestConflict):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            session_ids=session_ids,
            reason="withdraw",
            as_of=BEFORE,
        )
    assert {
        row.leave_transaction_id
        for row in _movements(db, employee.job_code, "restoration")
    } == movement_ids
    balance = _balance(db, employee.job_code)
    assert balance.used_quantity == ZERO
    assert balance.available_quantity == Decimal("2.0000")
    assert len(_cancellations(db, submitted.leave_request_code)) == 1


def test_inconsistent_allocation_coverage_rolls_back(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    allocation = _allocations(db, employee.job_code)[0]
    allocation.quantity = QUARTER
    db.flush()
    calls, commit, rollback = _guard(db)
    try:
        with pytest.raises(RequestError, match="do not match the session"):
            cancel_request(
                db,
                leave_request_code=submitted.leave_request_code,
                actor_user_id=employee.user_id,
                session_ids=_all_ids(submitted),
                reason="coverage",
                as_of=MONDAY,
            )
        assert calls == []
    finally:
        db.commit = commit
        db.rollback = rollback

    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "pending"
    assert _cancellations(db, submitted.leave_request_code) == []
    assert _movements(db, employee.job_code, "reservation_release") == []
    assert all(day.blocks_calendar is True for day in _days(db, submitted.leave_request_code))
    assert _balance(db, employee.job_code).reserved_quantity == ONE
    db.refresh(allocation)
    assert allocation.quantity == QUARTER


def test_a_ledger_failure_rolls_back_the_cancellation(db, monkeypatch):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)

    def _stop(*_args, **_kwargs):
        raise RuntimeError("stop")

    monkeypatch.setattr("services.leave.request_service.post_transaction", _stop)
    calls, commit, rollback = _guard(db)
    try:
        with pytest.raises(RuntimeError, match="stop"):
            cancel_request(
                db,
                leave_request_code=submitted.leave_request_code,
                actor_user_id=employee.user_id,
                session_ids=_all_ids(submitted),
                reason="stop",
                as_of=MONDAY,
            )
        assert calls == []
    finally:
        db.commit = commit
        db.rollback = rollback

    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "pending"
    assert _cancellations(db, submitted.leave_request_code) == []
    assert (
        db.scalars(
            select(nc_leave_cancellation_day).where(
                nc_leave_cancellation_day.leave_request_day_id.in_(_all_ids(submitted))
            )
        ).all()
        == []
    )
    assert _movements(db, employee.job_code, "reservation_release") == []
    assert _events(db, employee.job_code, "leave_cancelled") == []
    assert all(day.blocks_calendar is True for day in _days(db, submitted.leave_request_code))
    assert _balance(db, employee.job_code).reserved_quantity == ONE


def test_an_employee_cannot_cancel_another_employees_request(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    _employee(db, manager)
    with pytest.raises(RequestForbidden, match="only their own request"):
        cancel_request(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=manager.user_id,
            session_ids=_all_ids(submitted),
            reason="manager trying",
            as_of=MONDAY,
        )
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "pending"
    assert _cancellations(db, submitted.leave_request_code) == []
    assert _balance(db, employee.job_code).reserved_quantity == ONE


def test_a_user_without_active_hr_membership_cannot_cancel_exceptionally(db):
    _employee_row, _manager, _reviewer_user, submitted = _office(db, manager=True, start=FUTURE)
    outsider = _user(db, access_level=3)
    with pytest.raises(RequestForbidden, match="HR Admin access is required"):
        cancel_hr(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=outsider.user_id,
            session_ids=_all_ids(submitted),
            reason="not a reviewer",
            as_of=AFTER,
        )
    inactive = _reviewer(db, active=False)
    with pytest.raises(RequestForbidden, match="HR Admin access is required"):
        cancel_hr(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=inactive.user_id,
            session_ids=_all_ids(submitted),
            reason="inactive",
            as_of=AFTER,
        )
    assert _cancellations(db, submitted.leave_request_code) == []


def test_expiry_processed_buckets_expire_released_and_restored_quantity(db):
    employee, manager, _reviewer_user, pending = _office(db, manager=True)
    bucket = _bucket(db, employee.job_code)
    post_transaction(
        db,
        LedgerPost(
            entry_type="expiry",
            idempotency_key=f"expiry-pending:{bucket.leave_balance_bucket_id}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            expired_delta=ONE,
        ),
    )
    bucket.expiry_processed_at = datetime.now(timezone.utc)
    db.flush()
    cancel_request(
        db,
        leave_request_code=pending.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=_all_ids(pending),
        reason="release after expiry",
        as_of=MONDAY,
    )
    released = _movements(db, employee.job_code, "reservation_release")
    assert sum(row.reserved_delta for row in released) == -ONE
    assert sum(row.expired_delta for row in released) == ONE
    pending_balance = _balance(db, employee.job_code)
    assert pending_balance.reserved_quantity == ZERO
    assert pending_balance.expired_quantity == Decimal("2.0000")
    assert pending_balance.available_quantity == ZERO

    approved_employee = _employee(db)
    approved_manager = _user(db)
    _credit(db, approved_employee)
    approved = _submit(
        db,
        approved_employee,
        approved_manager,
        start_date=FUTURE,
        end_date=FUTURE,
        submitted_at=_at(FUTURE),
    )
    _approve(db, approved, approved_manager)
    approved_bucket = _bucket(db, approved_employee.job_code)
    post_transaction(
        db,
        LedgerPost(
            entry_type="expiry",
            idempotency_key=f"expiry-approved:{approved_bucket.leave_balance_bucket_id}",
            leave_balance_bucket_id=approved_bucket.leave_balance_bucket_id,
            actor_kind="system",
            expired_delta=ONE,
        ),
    )
    approved_bucket.expiry_processed_at = datetime.now(timezone.utc)
    db.flush()
    cancel_request(
        db,
        leave_request_code=approved.leave_request_code,
        actor_user_id=approved_employee.user_id,
        session_ids=_all_ids(approved),
        reason="restore after expiry",
        as_of=BEFORE,
    )
    restored = _movements(db, approved_employee.job_code, "restoration")
    assert sum(row.used_delta for row in restored) == -ONE
    assert sum(row.expired_delta for row in restored) == ONE
    approved_balance = _balance(db, approved_employee.job_code)
    assert approved_balance.used_quantity == ZERO
    assert approved_balance.expired_quantity == Decimal("2.0000")
    assert approved_balance.available_quantity == ZERO


def test_concurrent_cancellations_release_one_reservation(postgres_engine):
    with postgres_engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
        for model in (
            nc_leave_outbox,
            nc_notification,
                    nc_company_holiday,
        ):
            model.__table__.create(connection, checkfirst=True)

    identity = _seed_pending(postgres_engine)
    holder_ready = threading.Event()
    waiter_starting = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    conflicts: list[BaseException] = []
    results: dict[str, object] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            results["first"] = cancel_request(
                session,
                leave_request_code=identity["request_code"],
                actor_user_id=identity["employee_user_id"],
                session_ids=identity["session_ids"],
                reason="first cancellation",
                as_of=MONDAY,
            )
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding cancellation was not released")
            session.commit()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
            holder_ready.set()
        finally:
            session.close()
            connection.close()

    def _wait() -> None:
        if not holder_ready.wait(15):
            errors.append(TimeoutError("the holding cancellation did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        waiter_starting.set()
        try:
            cancel_request(
                session,
                leave_request_code=identity["request_code"],
                actor_user_id=identity["employee_user_id"],
                session_ids=identity["session_ids"],
                reason="second cancellation",
                as_of=MONDAY,
            )
            errors.append(RuntimeError("the second cancellation was applied"))
            session.commit()
        except RequestConflict as exc:
            conflicts.append(exc)
            session.rollback()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            connection.close()

    holder = threading.Thread(target=_hold)
    waiter = threading.Thread(target=_wait)
    try:
        holder.start()
        assert holder_ready.wait(15)
        waiter.start()
        assert waiter_starting.wait(15)
        waiter_lock = _await_request_lock(postgres_engine)
        assert waiter_lock[1] == "Lock"
        assert waiter_lock[2] == "transactionid"
        assert waiter_lock[3] == "transactionid"
        assert waiter_lock[4] == "ShareLock"
        assert waiter_lock[5] == "nc_leave_request"
        release_holder.set()
        holder.join(20)
        waiter.join(20)
        assert not holder.is_alive()
        assert not waiter.is_alive()
        assert errors == []
        assert len(conflicts) == 1
        first = results["first"]
        assert first.status == "cancelled"
        session, connection = _connected(postgres_engine)
        try:
            releases = _movements(session, identity["job_code"], "reservation_release")
            assert {row.idempotency_key for row in releases} == {
                f"release-reserved:{first.leave_cancellation_id}:{allocation_id}"
                for allocation_id in identity["allocation_ids"]
            }
            assert len(_events(session, identity["job_code"], "leave_cancelled")) == 1
            assert len(_cancellations(session, identity["request_code"])) == 1
            balance = _balance(session, identity["job_code"])
            assert balance.reserved_quantity == ZERO
            assert balance.used_quantity == ZERO
            assert balance.available_quantity == Decimal("2.0000")
        finally:
            session.close()
            connection.close()
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_seed(postgres_engine, identity)


def test_deactivated_reviewer_cannot_cancel_after_the_lock(postgres_engine):
    with postgres_engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
        for model in (
            nc_leave_outbox,
            nc_notification,
                    nc_company_holiday,
        ):
            model.__table__.create(connection, checkfirst=True)
    identity = _seed_approved_for_hr_cancel(postgres_engine)
    try:
        lock_row, error = _race_deactivated_reviewer(
            postgres_engine,
            identity,
            lambda session: cancel_hr(
                session,
                leave_request_code=identity["request_code"],
                actor_user_id=identity["other_id"],
                session_ids=identity["session_ids"],
                reason="stale reviewer",
                as_of=MONDAY,
            ),
            RequestForbidden,
        )
        _assert_reviewer_wait(lock_row)
        assert error.status_code == 403
        session, connection = _connected(postgres_engine)
        try:
            stored = session.get(nc_leave_request, identity["request_code"])
            assert stored.status == "approved"
            assert _cancellations(session, identity["request_code"]) == []
            assert _movements(session, identity["job_code"], "restoration") == []
            assert _events(session, identity["job_code"], "leave_cancelled") == []
            other = session.get(nc_user, identity["other_id"])
            assert other.accessLevel == 1
        finally:
            session.close()
            connection.close()
    finally:
        _delete_seed(postgres_engine, identity)


def _seed_approved_for_hr_cancel(engine) -> dict:
    session, connection = _connected(engine)
    try:
        policy = _policy(session)
        employee = _employee(session)
        manager = _user(session)
        actor = _reviewer(session)
        other = _reviewer(session)
        _credit(session, employee)
        submitted = _submit(session, employee, manager)
        decide(
            session,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=manager.user_id,
            actor_kind="manager",
            decision="approve",
        )
        identity = {
            "job_code": employee.job_code,
            "actor_id": actor.user_id,
            "other_id": other.user_id,
            "user_ids": (
                employee.user_id,
                manager.user_id,
                actor.user_id,
                other.user_id,
            ),
            "policy_id": policy.leave_policy_id,
            "request_code": submitted.leave_request_code,
            "session_ids": _all_ids(submitted),
            "allocation_ids": [
                row.leave_allocation_id for row in _allocations(session, employee.job_code)
            ],
        }
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _await_request_lock(engine) -> tuple:
    """Poll until the second cancellation is blocked on the open request-row lock.

    PostgreSQL reports that wait as an ungranted ``transactionid`` ShareLock
    on the holder's transaction. ``pg_stat_activity.query`` is truncated before
    the ``FOR UPDATE`` clause, so the waiting statement is identified by its
    request-table select list.
    """

    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(
                f"Lock observer is not connected to nucleus_alembic_scratch. "
                f"Refusing database {current!r}.",
                pytrace=False,
            )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            rows = connection.execute(
                text(
                    """
                    SELECT DISTINCT blocked.pid,
                           blocked.wait_event_type,
                           blocked.wait_event,
                           waiting_lock.locktype,
                           waiting_lock.mode,
                           relation.relname
                    FROM pg_stat_activity AS blocked
                    JOIN pg_locks AS waiting_lock
                      ON waiting_lock.pid = blocked.pid
                     AND NOT waiting_lock.granted
                     AND waiting_lock.locktype = 'transactionid'
                     AND waiting_lock.mode = 'ShareLock'
                    JOIN pg_locks AS held_lock
                      ON held_lock.locktype = 'transactionid'
                     AND held_lock.transactionid = waiting_lock.transactionid
                     AND held_lock.granted
                     AND held_lock.mode = 'ExclusiveLock'
                     AND held_lock.pid <> blocked.pid
                    JOIN pg_locks AS holder_row
                      ON holder_row.pid = held_lock.pid
                     AND holder_row.granted
                     AND holder_row.locktype = 'relation'
                     AND holder_row.mode = 'RowShareLock'
                    JOIN pg_class AS relation ON relation.oid = holder_row.relation
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE blocked.datname = current_database()
                      AND blocked.wait_event_type = 'Lock'
                      AND blocked.wait_event = 'transactionid'
                      AND namespace.nspname = 'leave_ledger_it'
                      AND relation.relname = 'nc_leave_request'
                      AND blocked.query LIKE 'SELECT leave_ledger_it.nc_leave_request.%'
                    """
                )
            ).all()
            if rows:
                return rows[0]
            time.sleep(0.02)
        pytest.fail(
            "second cancellation did not wait on the open nc_leave_request row lock",
            pytrace=False,
        )
    finally:
        connection.close()


def _connected(engine) -> tuple[Session, object]:
    connection = engine.connect()
    session = Session(bind=connection)
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        session.close()
        connection.close()
        pytest.fail(f"Refusing database {current!r}.", pytrace=False)
    return session, connection


def _seed_pending(engine) -> dict:
    session, connection = _connected(engine)
    try:
        policy = _policy(session)
        employee = _employee(session)
        _credit(session, employee)
        submitted = _submit(session, employee)
        identity = {
            "job_code": employee.job_code,
            "employee_user_id": employee.user_id,
            "user_ids": (employee.user_id,),
            "policy_id": policy.leave_policy_id,
            "request_code": submitted.leave_request_code,
            "session_ids": _all_ids(submitted),
            "allocation_ids": [
                row.leave_allocation_id for row in _allocations(session, employee.job_code)
            ],
        }
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_seed(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        job = identity["job_code"]
        request_ids = select(nc_leave_request.leave_request_code).where(
            nc_leave_request.job_code == job
        )
        day_ids = select(nc_leave_request_day.leave_request_day_id).where(
            nc_leave_request_day.job_code == job
        )
        session.execute(delete(nc_leave_outbox).where(nc_leave_outbox.job_code == job))
        session.execute(
            delete(nc_leave_transaction).where(nc_leave_transaction.job_code == job)
        )
        session.execute(
            delete(nc_leave_cancellation_day).where(
                nc_leave_cancellation_day.leave_request_day_id.in_(day_ids)
            )
        )
        session.execute(
            delete(nc_leave_cancellation).where(
                nc_leave_cancellation.leave_request_code.in_(request_ids)
            )
        )
        session.execute(
            delete(nc_leave_allocation).where(
                nc_leave_allocation.leave_request_day_id.in_(day_ids)
            )
        )
        session.execute(
            delete(nc_leave_request_action).where(
                nc_leave_request_action.leave_request_code.in_(request_ids)
            )
        )
        session.execute(
            delete(nc_leave_request_day).where(nc_leave_request_day.job_code == job)
        )
        session.execute(delete(nc_leave_request).where(nc_leave_request.job_code == job))
        # Accrual decisions reference the buckets they credited (migration 20261210_33).
        session.execute(delete(nc_leave_accrual_assessment).where(nc_leave_accrual_assessment.job_code == job))
        session.execute(
            delete(nc_leave_balance_bucket).where(nc_leave_balance_bucket.job_code == job)
        )
        session.execute(delete(nc_leave_balance).where(nc_leave_balance.job_code == job))
        session.execute(
            delete(nc_leave_type).where(
                nc_leave_type.leave_policy_id == identity["policy_id"]
            )
        )
        session.execute(
            delete(nc_leave_policy).where(
                nc_leave_policy.leave_policy_id == identity["policy_id"]
            )
        )
        session.execute(delete(nc_EmployeeDetails).where(nc_EmployeeDetails.job_code == job))
        session.execute(delete(nc_user).where(nc_user.user_id.in_(identity["user_ids"])))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _assert_reviewer_wait(lock_row) -> None:
    assert lock_row[1] == "Lock"
    assert lock_row[2] == "transactionid"
    assert lock_row[3] == "transactionid"
    assert lock_row[4] == "ShareLock"
    assert lock_row[5] == "nc_user"


def _race_deactivated_reviewer(engine, identity: dict, operation, forbidden):
    """Deactivate ``other_id`` and run ``operation`` while that lock is held.

    The lock row is observed before the holder commits, so the operation is
    still waiting on the reviewer row.
    """

    holder_ready = threading.Event()
    waiter_starting = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    caught: list[BaseException] = []

    def _hold() -> None:
        session, connection = _connected(engine)
        try:
            holder = session.scalars(
                select(nc_user)
                .where(nc_user.user_id == identity["other_id"])
                .with_for_update()
            ).one()
            holder.accessLevel = 1
            session.flush()
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding deactivation was not released")
            session.commit()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
            holder_ready.set()
        finally:
            session.close()
            connection.close()

    def _wait() -> None:
        if not holder_ready.wait(15):
            errors.append(TimeoutError("the holding deactivation did not become ready"))
            return
        session, connection = _connected(engine)
        waiter_starting.set()
        try:
            operation(session)
            session.commit()
            errors.append(AssertionError("the deactivated reviewer completed the operation"))
        except forbidden as exc:
            caught.append(exc)
            session.rollback()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            connection.close()

    holder = threading.Thread(target=_hold)
    waiter = threading.Thread(target=_wait)
    try:
        holder.start()
        assert holder_ready.wait(15)
        waiter.start()
        assert waiter_starting.wait(15)
        lock_row = _await_reviewer_lock(engine)
        release_holder.set()
        holder.join(20)
        waiter.join(20)
        assert not holder.is_alive()
        assert not waiter.is_alive()
        assert errors == []
        assert len(caught) == 1
        return lock_row, caught[0]
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)


def _await_reviewer_lock(engine) -> tuple:
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(f"Refusing database {current!r}.", pytrace=False)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            rows = connection.execute(
                text(
                    """
                    SELECT DISTINCT blocked.pid,
                           blocked.wait_event_type,
                           blocked.wait_event,
                           waiting_lock.locktype,
                           waiting_lock.mode,
                           relation.relname
                    FROM pg_stat_activity AS blocked
                    JOIN pg_locks AS waiting_lock
                      ON waiting_lock.pid = blocked.pid
                     AND NOT waiting_lock.granted
                     AND waiting_lock.locktype = 'transactionid'
                     AND waiting_lock.mode = 'ShareLock'
                    JOIN pg_locks AS held_lock
                      ON held_lock.locktype = 'transactionid'
                     AND held_lock.transactionid = waiting_lock.transactionid
                     AND held_lock.granted
                     AND held_lock.mode = 'ExclusiveLock'
                     AND held_lock.pid <> blocked.pid
                    JOIN pg_locks AS holder_row
                      ON holder_row.pid = held_lock.pid
                     AND holder_row.granted
                     AND holder_row.locktype = 'relation'
                     AND holder_row.mode = 'RowShareLock'
                    JOIN pg_class AS relation ON relation.oid = holder_row.relation
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE blocked.datname = current_database()
                      AND blocked.wait_event_type = 'Lock'
                      AND blocked.wait_event = 'transactionid'
                      AND namespace.nspname = 'leave_ledger_it'
                      AND relation.relname = 'nc_user'
                      AND blocked.query LIKE 'SELECT leave_ledger_it.nc_user.%'
                    """
                )
            ).all()
            if rows:
                return rows[0]
            time.sleep(0.02)
        pytest.fail(
            "HR mutation did not wait on the open nc_user row lock",
            pytrace=False,
        )
    finally:
        connection.close()
