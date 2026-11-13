"""Leave request submission on nucleus_alembic_scratch.

PostgreSQL tests use ``postgres_db``. That fixture reads ``TEST_DATABASE_URL``
only and checks ``current_database()`` before the test writes. Outbox,
notification, reviewer, and holiday tables are created inside the rolled-back
transaction. ``reporting_manager_user_id`` is not a mapped column.
"""

import itertools
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_notification import (
    nc_leave_hr_reviewer,
    nc_leave_outbox,
    nc_notification,
)
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import (
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from models.user import nc_user
from services.leave.accrual_service import accrue_month, allocate_upfront
from services.leave.balance_service import reserve_request
from services.leave.request_service import (
    RequestConflict,
    RequestError,
    submit_hr_exception,
    submit_request,
)

_CODES = itertools.count(160000)
ZERO = Decimal("0.0000")
HALF = Decimal("0.5000")
ONE = Decimal("1.0000")
SEVEN = Decimal("7.0000")
SIXTEEN = Decimal("16.0000")
YEAR = 2026
MONDAY = date(2026, 3, 2)
TUESDAY = date(2026, 3, 3)
FRIDAY = date(2026, 3, 6)
NEXT_MONDAY = date(2026, 3, 9)
HOLIDAY = date(2026, 3, 10)
JANUARY_DAY = date(2026, 1, 15)
FEBRUARY_DAY = date(2026, 2, 2)
EARLY = date(2026, 1, 5)
WITHIN_SEVEN = date(2026, 1, 12)
OUTSIDE_SEVEN = date(2026, 1, 13)
DECEMBER_DAY = date(2026, 12, 15)


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    nc_leave_outbox.__table__.create(connection, checkfirst=True)
    nc_notification.__table__.create(connection, checkfirst=True)
    nc_leave_hr_reviewer.__table__.create(connection, checkfirst=True)
    nc_company_holiday.__table__.create(connection, checkfirst=True)
    for name in (
        "nc_leave_outbox",
        "nc_notification",
        "nc_leave_hr_reviewer",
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


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Submit",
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
        ("CL", SEVEN, "upfront", "year_start", False, None, 1),
        ("SL", SEVEN, "upfront", "year_start", False, None, 2),
        ("EL", SIXTEEN, "monthly", "month_end", True, Decimal("30.0000"), 3),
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


def _type(session, policy: nc_leave_policy, type_code: str) -> nc_leave_type:
    return session.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == policy.leave_policy_id,
            nc_leave_type.type_code == type_code,
        )
    ).one()


def _credit_cl(session, employee: nc_EmployeeDetails) -> None:
    employee.date_of_joining = date(YEAR, 1, 1)
    allocate_upfront(session, employee.job_code, YEAR, "CL")


def _reviewer(session, *, active: bool) -> nc_user:
    user = _user(session)
    session.add(nc_leave_hr_reviewer(user_id=user.user_id, is_active=active))
    session.flush()
    return user


def _requests(session, job_code) -> list[nc_leave_request]:
    return list(
        session.scalars(
            select(nc_leave_request).where(nc_leave_request.job_code == job_code)
        ).all()
    )


def _days(session, job_code) -> list[nc_leave_request_day]:
    return list(
        session.scalars(
            select(nc_leave_request_day)
            .where(nc_leave_request_day.job_code == job_code)
            .order_by(nc_leave_request_day.leave_date, nc_leave_request_day.session)
        ).all()
    )


def _actions(session, job_code) -> list[nc_leave_request_action]:
    request_ids = select(nc_leave_request.leave_request_code).where(
        nc_leave_request.job_code == job_code
    )
    return list(
        session.scalars(
            select(nc_leave_request_action).where(
                nc_leave_request_action.leave_request_code.in_(request_ids)
            )
        ).all()
    )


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


def _reservations(session, job_code) -> list[nc_leave_transaction]:
    return list(
        session.scalars(
            select(nc_leave_transaction).where(
                nc_leave_transaction.job_code == job_code,
                nc_leave_transaction.entry_type == "reservation",
            )
        ).all()
    )


def _submitted_events(session, job_code) -> list[nc_leave_outbox]:
    return list(
        session.scalars(
            select(nc_leave_outbox).where(
                nc_leave_outbox.job_code == job_code,
                nc_leave_outbox.event_type == "leave_submitted",
            )
        ).all()
    )


def _notifications(session, leave_request_code) -> list[nc_notification]:
    return list(
        session.scalars(
            select(nc_notification).where(
                nc_notification.leave_request_code == leave_request_code
            )
        ).all()
    )


def _balance(session, job_code, type_code: str) -> nc_leave_balance:
    balance = session.scalars(
        select(nc_leave_balance).where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == type_code,
            nc_leave_balance.leave_year == YEAR,
        )
    ).one()
    session.refresh(balance)
    return balance


def _submit(session, employee, **overrides):
    values = {
        "member_id": employee.user_id,
        "type_code": "CL",
        "start_date": MONDAY,
        "end_date": MONDAY,
        "portion": "full",
        "submitted_at": _at(MONDAY),
    }
    values.update(overrides)
    return submit_request(session, **values)


def _occupy(
    session,
    employee: nc_EmployeeDetails,
    policy: nc_leave_policy,
    leave_type: nc_leave_type,
    day: date,
    *,
    status: str,
    blocks: bool,
) -> nc_leave_request:
    request = nc_leave_request(
        job_code=employee.job_code,
        leave_policy_id=policy.leave_policy_id,
        leave_type_id=leave_type.leave_type_id,
        type_code=leave_type.type_code,
        leave_year=day.year,
        status=status,
        is_retroactive=False,
        retroactive_window_days=policy.retroactive_window_days,
        is_hr_exception=False,
        routed_to="hr",
        assigned_approver_user_id=None,
        submitted_by_user_id=employee.user_id,
        submitted_at=_at(day),
        start_date=day,
        end_date=day,
        total_quantity=HALF,
        reservation_cycle=1,
    )
    session.add(request)
    session.flush()
    session.add(
        nc_leave_request_day(
            leave_request_code=request.leave_request_code,
            job_code=employee.job_code,
            leave_date=day,
            session="first_half",
            quantity=HALF,
            blocks_calendar=blocks,
        )
    )
    session.flush()
    return request


def test_full_day_submission_reserves_and_records_outbox(db):
    _policy(db)
    employee = _employee(db)
    reviewer = _reviewer(db, active=True)
    _credit_cl(db, employee)
    commits: list[str] = []
    original = db.commit

    def _commit(*args, **kwargs):
        commits.append("commit")
        return original(*args, **kwargs)

    db.commit = _commit
    try:
        result = _submit(db, employee)
        assert commits == []
    finally:
        db.commit = original
    assert result.status == "pending"
    assert result.total_quantity == ONE
    assert result.routed_to == "hr"
    assert result.assigned_approver_user_id is None
    assert [(item.leave_date, item.session) for item in result.sessions] == [
        (MONDAY, "first_half"),
        (MONDAY, "second_half"),
    ]
    stored = db.get(nc_leave_request, result.leave_request_code)
    assert stored.leave_policy_id is not None
    assert stored.retroactive_window_days == 7
    assert stored.is_retroactive is False
    balance = _balance(db, employee.job_code, "CL")
    assert balance.reserved_quantity == ONE
    assert balance.used_quantity == ZERO
    assert len(_allocations(db, employee.job_code)) == 2
    reservations = _reservations(db, employee.job_code)
    assert len(reservations) == 2
    assert sum(row.reserved_delta for row in reservations) == ONE
    assert all(row.used_delta == ZERO for row in reservations)
    actions = _actions(db, employee.job_code)
    assert len(actions) == 1
    assert actions[0].action_type == "submit"
    assert actions[0].actor_kind == "employee"
    events = _submitted_events(db, employee.job_code)
    assert len(events) == 1
    assert events[0].idempotency_key == f"leave_submitted:{result.leave_request_code}"
    assert events[0].status == "pending"
    assert str(reviewer.user_id) in events[0].payload["hr_reviewer_user_ids"]
    assert str(employee.user_id) in events[0].payload["recipient_user_ids"]
    assert _notifications(db, result.leave_request_code) == []


def test_half_day_reserves_only_the_selected_session(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    _credit_cl(db, employee)

    result = _submit(db, employee, portion="first_half")

    assert result.total_quantity == HALF
    assert [item.session for item in result.sessions] == ["first_half"]
    assert [day.session for day in _days(db, employee.job_code)] == ["first_half"]
    balance = _balance(db, employee.job_code, "CL")
    assert balance.reserved_quantity == HALF
    assert balance.used_quantity == ZERO
    assert len(_allocations(db, employee.job_code)) == 1


def test_pending_overlap_rejects_and_rolls_back(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    _credit_cl(db, employee)
    first = _submit(db, employee, portion="first_half")
    before = (
        len(_requests(db, employee.job_code)),
        len(_days(db, employee.job_code)),
        len(_allocations(db, employee.job_code)),
        len(_actions(db, employee.job_code)),
        len(_reservations(db, employee.job_code)),
        len(_submitted_events(db, employee.job_code)),
    )

    with pytest.raises(RequestConflict) as caught:
        _submit(db, employee, portion="first_half")

    assert caught.value.status_code == 409
    assert "already requested" in str(caught.value)
    assert before == (
        len(_requests(db, employee.job_code)),
        len(_days(db, employee.job_code)),
        len(_allocations(db, employee.job_code)),
        len(_actions(db, employee.job_code)),
        len(_reservations(db, employee.job_code)),
        len(_submitted_events(db, employee.job_code)),
    )
    assert _balance(db, employee.job_code, "CL").reserved_quantity == HALF
    assert db.get(nc_leave_request, first.leave_request_code).status == "pending"


def test_approved_overlap_is_rejected(db):
    policy = _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    _credit_cl(db, employee)
    occupied = _occupy(
        db,
        employee,
        policy,
        _type(db, policy, "CL"),
        MONDAY,
        status="approved",
        blocks=True,
    )

    with pytest.raises(RequestConflict) as caught:
        _submit(db, employee, portion="first_half")

    assert caught.value.status_code == 409
    assert _requests(db, employee.job_code) == [occupied]
    assert _allocations(db, employee.job_code) == []
    assert _reservations(db, employee.job_code) == []
    assert _submitted_events(db, employee.job_code) == []
    assert _balance(db, employee.job_code, "CL").reserved_quantity == ZERO


def test_rejected_and_cancelled_do_not_block(db):
    policy = _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    _credit_cl(db, employee)
    leave_type = _type(db, policy, "CL")
    rejected = _occupy(
        db,
        employee,
        policy,
        leave_type,
        MONDAY,
        status="rejected",
        blocks=False,
    )
    cancelled = _occupy(
        db,
        employee,
        policy,
        leave_type,
        TUESDAY,
        status="cancelled",
        blocks=False,
    )

    monday = _submit(db, employee, start_date=MONDAY, end_date=MONDAY, portion="first_half")
    tuesday = _submit(
        db, employee, start_date=TUESDAY, end_date=TUESDAY, portion="first_half"
    )

    assert monday.status == "pending"
    assert tuesday.status == "pending"
    stored_days = _days(db, employee.job_code)
    assert any(
        day.leave_request_code == rejected.leave_request_code and day.blocks_calendar is False
        for day in stored_days
    )
    assert any(
        day.leave_request_code == cancelled.leave_request_code and day.blocks_calendar is False
        for day in stored_days
    )
    assert _balance(db, employee.job_code, "CL").reserved_quantity == ONE


def test_cross_year_request_is_rejected(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)

    with pytest.raises(RequestError) as caught:
        _submit(
            db,
            employee,
            start_date=date(2026, 12, 31),
            end_date=date(2027, 1, 4),
            submitted_at=_at(date(2026, 12, 31)),
        )

    assert caught.value.status_code == 422
    assert "31 December" in str(caught.value)
    assert _requests(db, employee.job_code) == []


def test_retroactive_within_seven_days_requires_reason_and_is_accepted(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    _credit_cl(db, employee)

    with pytest.raises(RequestError) as missing:
        _submit(
            db,
            employee,
            start_date=EARLY,
            end_date=EARLY,
            submitted_at=_at(WITHIN_SEVEN),
        )

    assert missing.value.status_code == 422
    assert "reason" in str(missing.value)
    assert _requests(db, employee.job_code) == []

    result = _submit(
        db,
        employee,
        start_date=EARLY,
        end_date=EARLY,
        reason="medical appointment",
        submitted_at=_at(WITHIN_SEVEN),
    )

    stored = db.get(nc_leave_request, result.leave_request_code)
    assert result.is_retroactive is True
    assert result.is_hr_exception is False
    assert stored.retroactive_window_days == 7
    assert stored.reason == "medical appointment"
    assert _balance(db, employee.job_code, "CL").reserved_quantity == ONE


def test_retroactive_outside_window_requires_hr_exception(db):
    _policy(db)
    employee = _employee(db)
    _credit_cl(db, employee)
    reviewer = _reviewer(db, active=True)

    with pytest.raises(RequestError) as employee_attempt:
        _submit(
            db,
            employee,
            start_date=EARLY,
            end_date=EARLY,
            reason="medical appointment",
            submitted_at=_at(OUTSIDE_SEVEN),
        )

    assert employee_attempt.value.status_code == 422
    assert "HR exception" in str(employee_attempt.value)
    assert _requests(db, employee.job_code) == []

    with pytest.raises(RequestError) as inside_window:
        submit_hr_exception(
            db,
            reviewer_user_id=reviewer.user_id,
            job_code=employee.job_code,
            type_code="CL",
            start_date=EARLY,
            end_date=EARLY,
            portion="full",
            hr_exception_reason="records were late",
            reason="medical appointment",
            submitted_at=_at(WITHIN_SEVEN),
        )

    assert inside_window.value.status_code == 422
    assert "outside the retroactive window" in str(inside_window.value)
    assert _requests(db, employee.job_code) == []

    with pytest.raises(RequestError):
        submit_hr_exception(
            db,
            reviewer_user_id=reviewer.user_id,
            job_code=employee.job_code,
            type_code="CL",
            start_date=EARLY,
            end_date=EARLY,
            portion="full",
            hr_exception_reason="  ",
            reason="medical appointment",
            submitted_at=_at(OUTSIDE_SEVEN),
        )
    assert _requests(db, employee.job_code) == []

    result = submit_hr_exception(
        db,
        reviewer_user_id=reviewer.user_id,
        job_code=employee.job_code,
        type_code="CL",
        start_date=EARLY,
        end_date=EARLY,
        portion="full",
        hr_exception_reason="records were late",
        reason="medical appointment",
        submitted_at=_at(OUTSIDE_SEVEN),
    )

    stored = db.get(nc_leave_request, result.leave_request_code)
    assert result.is_hr_exception is True
    assert result.is_retroactive is True
    assert stored.hr_exception_by == reviewer.user_id
    assert stored.hr_exception_reason == "records were late"
    assert stored.submitted_by_user_id == reviewer.user_id
    assert _balance(db, employee.job_code, "CL").reserved_quantity == ONE
    assert _balance(db, employee.job_code, "CL").used_quantity == ZERO
    actions = _actions(db, employee.job_code)
    assert len(actions) == 1
    assert actions[0].actor_kind == "hr"


def test_earned_leave_before_credit_date_is_rejected(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    employee.date_of_joining = date(YEAR, 1, 1)
    accrue_month(db, employee.job_code, date(YEAR, 1, 31), as_of=date(YEAR, 1, 31))

    with pytest.raises(RequestConflict) as caught:
        _submit(
            db,
            employee,
            type_code="EL",
            start_date=JANUARY_DAY,
            end_date=JANUARY_DAY,
            submitted_at=_at(JANUARY_DAY),
        )

    assert caught.value.status_code == 409
    assert _requests(db, employee.job_code) == []
    assert _allocations(db, employee.job_code) == []
    assert _reservations(db, employee.job_code) == []

    result = _submit(
        db,
        employee,
        type_code="EL",
        start_date=FEBRUARY_DAY,
        end_date=FEBRUARY_DAY,
        submitted_at=_at(FEBRUARY_DAY),
    )

    assert result.start_date == FEBRUARY_DAY
    balance = _balance(db, employee.job_code, "EL")
    assert balance.reserved_quantity == ONE
    assert balance.used_quantity == ZERO
    bucket = db.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.job_code == employee.job_code,
            nc_leave_balance_bucket.type_code == "EL",
        )
    ).one()
    assert bucket.credit_date == date(YEAR, 1, 31)
    assert bucket.reserved_quantity == ONE


def test_insufficient_balance_leaves_no_request(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    employee.date_of_joining = DECEMBER_DAY
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    balance = _balance(db, employee.job_code, "CL")
    assert balance.credited_quantity < ONE

    with pytest.raises(RequestConflict) as caught:
        _submit(
            db,
            employee,
            start_date=DECEMBER_DAY,
            end_date=DECEMBER_DAY,
            submitted_at=_at(DECEMBER_DAY),
        )

    assert caught.value.status_code == 409
    assert "insufficient" in str(caught.value)
    assert _requests(db, employee.job_code) == []
    assert _days(db, employee.job_code) == []
    assert _allocations(db, employee.job_code) == []
    assert _actions(db, employee.job_code) == []
    assert _reservations(db, employee.job_code) == []
    assert _submitted_events(db, employee.job_code) == []
    refreshed = _balance(db, employee.job_code, "CL")
    assert refreshed.reserved_quantity == ZERO
    assert refreshed.used_quantity == ZERO


def test_manager_route_uses_the_identity_helper(db):
    _policy(db)
    employee = _employee(db)
    manager = _user(db)
    _credit_cl(db, employee)
    mapped = db.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'leave_ledger_it' "
            "AND table_name = 'nc_employee_details' "
            "AND column_name = 'reporting_manager_user_id'"
        )
    ).scalar_one_or_none()
    assert mapped is None
    employee.reporting_manager_user_id = manager.user_id

    result = _submit(db, employee)

    stored = db.get(nc_leave_request, result.leave_request_code)
    assert result.routed_to == "manager"
    assert result.assigned_approver_user_id == manager.user_id
    assert stored.assigned_approver_user_id == manager.user_id
    event = _submitted_events(db, employee.job_code)[0]
    assert set(event.payload) == {
        "leave_request_code",
        "job_code",
        "user_id",
        "type_code",
        "leave_year",
        "start_date",
        "end_date",
        "total_quantity",
        "routed_to",
        "assigned_approver_user_id",
        "recipient_user_ids",
    }
    assert str(manager.user_id) in event.payload["recipient_user_ids"]
    assert str(employee.user_id) in event.payload["recipient_user_ids"]


def test_hr_route_when_no_manager_is_assigned(db):
    _policy(db)
    employee = _employee(db)
    inactive = _reviewer(db, active=False)
    active = _reviewer(db, active=True)
    _credit_cl(db, employee)
    assert getattr(employee, "reporting_manager_user_id", None) is None

    result = _submit(db, employee)

    assert result.routed_to == "hr"
    assert result.assigned_approver_user_id is None
    event = _submitted_events(db, employee.job_code)[0]
    reviewers = event.payload["hr_reviewer_user_ids"]
    assert reviewers == [str(active.user_id)]
    assert str(inactive.user_id) not in reviewers
    assert _notifications(db, result.leave_request_code) == []


def test_submission_succeeds_without_manager_or_active_reviewer(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=False)
    _credit_cl(db, employee)
    assert getattr(employee, "reporting_manager_user_id", None) is None

    result = _submit(db, employee)

    assert result.status == "pending"
    assert result.routed_to == "hr"
    assert result.assigned_approver_user_id is None
    balance = _balance(db, employee.job_code, "CL")
    assert balance.reserved_quantity == result.total_quantity
    assert balance.used_quantity == ZERO
    events = _submitted_events(db, employee.job_code)
    assert len(events) == 1
    assert events[0].payload["hr_reviewer_user_ids"] == []
    assert events[0].payload["recipient_user_ids"] == [str(employee.user_id)]
    assert _notifications(db, result.leave_request_code) == []


def test_replay_does_not_duplicate_reservations(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    _credit_cl(db, employee)
    first = _submit(db, employee, portion="first_half")
    allocation_ids = {
        row.leave_allocation_id for row in _allocations(db, employee.job_code)
    }
    reservation_ids = {
        row.leave_transaction_id for row in _reservations(db, employee.job_code)
    }
    reserved = _balance(db, employee.job_code, "CL").reserved_quantity

    replayed = reserve_request(
        db,
        leave_request_code=first.leave_request_code,
        actor_kind="employee",
        actor_user_id=employee.user_id,
    )

    assert {row.leave_allocation_id for row in replayed} == allocation_ids
    assert {
        row.leave_transaction_id for row in _reservations(db, employee.job_code)
    } == reservation_ids
    assert _balance(db, employee.job_code, "CL").reserved_quantity == reserved

    with pytest.raises(RequestConflict):
        _submit(db, employee, portion="first_half")

    assert {
        row.leave_allocation_id for row in _allocations(db, employee.job_code)
    } == allocation_ids
    assert {
        row.leave_transaction_id for row in _reservations(db, employee.job_code)
    } == reservation_ids
    assert len(_submitted_events(db, employee.job_code)) == 1
    assert _balance(db, employee.job_code, "CL").reserved_quantity == reserved


def test_weekends_and_current_holidays_are_excluded(db):
    _policy(db)
    employee = _employee(db)
    _reviewer(db, active=True)
    _credit_cl(db, employee)
    db.add(
        nc_company_holiday(
            holiday_date=HOLIDAY,
            holiday_name="Foundation day",
            is_current=True,
        )
    )
    db.flush()

    result = _submit(
        db,
        employee,
        start_date=FRIDAY,
        end_date=NEXT_MONDAY,
        submitted_at=_at(FRIDAY),
    )

    assert [item.leave_date for item in result.sessions] == [
        FRIDAY,
        FRIDAY,
        NEXT_MONDAY,
        NEXT_MONDAY,
    ]
    assert result.total_quantity == Decimal("2.0000")

    with pytest.raises(RequestError) as caught:
        _submit(
            db,
            employee,
            start_date=HOLIDAY,
            end_date=HOLIDAY,
            submitted_at=_at(HOLIDAY),
        )

    assert caught.value.status_code == 422
    assert "no working days" in str(caught.value)
    assert all(day.leave_date != HOLIDAY for day in _days(db, employee.job_code))
