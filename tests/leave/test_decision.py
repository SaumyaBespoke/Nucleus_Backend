"""Leave decisions on nucleus_alembic_scratch.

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
from models.leave_policy import (
    nc_company_holiday,
    nc_leave_policy,
    nc_leave_type,
)
from models.leave_request import (
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from models.user import nc_user
from services.leave.accrual_service import accrue_month
from services.leave.decision_service import (
    DecisionConflict,
    DecisionError,
    DecisionForbidden,
    decide,
    reverse_approval,
)
from services.leave.ledger import LedgerPost, post_transaction
from services.leave.request_service import submit_request

_CODES = itertools.count(180000)
ZERO = Decimal("0.0000")
ONE = Decimal("1.0000")
SEVEN = Decimal("7.0000")
SIX = Decimal("6.0000")
SIXTEEN = Decimal("16.0000")
YEAR = 2026
MONDAY = date(2026, 3, 2)
TUESDAY = date(2026, 3, 3)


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


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Decision",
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
        (
            row.leave_allocation_id,
            row.leave_balance_bucket_id,
            row.quantity,
        )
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


def _actions(session, request_code, action_type: str) -> list[nc_leave_request_action]:
    return list(
        session.scalars(
            select(nc_leave_request_action).where(
                nc_leave_request_action.leave_request_code == request_code,
                nc_leave_request_action.action_type == action_type,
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


def _notifications(session, request_code) -> list[nc_notification]:
    return list(
        session.scalars(
            select(nc_notification).where(
                nc_notification.leave_request_code == request_code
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


def _office(session, *, manager: bool):
    _policy(session)
    employee = _employee(session)
    approver = _user(session) if manager else None
    reviewer = None if manager else _reviewer(session)
    _credit(session, employee)
    if manager:
        result = _submit(session, employee, approver)
    else:
        result = _submit(session, employee)
    return employee, approver, reviewer, result


def test_assigned_manager_approves_and_converts_reservations(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    before = _signature(db, employee.job_code)
    credited = _balance(db, employee.job_code).credited_quantity
    day_shape = [
        (day.leave_date, day.session, day.quantity, day.blocks_calendar)
        for day in _days(db, submitted.leave_request_code)
    ]
    calls, commit, rollback = _guard(db)
    try:
        decision = decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=manager.user_id,
            actor_kind="manager",
            decision="approve",
        )
        assert calls == []
    finally:
        db.commit = commit
        db.rollback = rollback

    assert decision.applied is True
    assert decision.status == "approved"
    assert decision.actor_kind == "manager"
    assert decision.action_type == "approve"
    stored = db.get(nc_leave_request, submitted.leave_request_code)
    assert stored.status == "approved"
    assert stored.decided_at is not None
    balance = _balance(db, employee.job_code)
    assert balance.credited_quantity == credited
    assert balance.reserved_quantity == ZERO
    assert balance.used_quantity == ONE
    assert _signature(db, employee.job_code) == before
    usages = _movements(db, employee.job_code, "usage")
    assert len(usages) == len(before)
    assert {row.idempotency_key for row in usages} == {
        f"usage:{allocation_id}" for allocation_id, _bucket_id, _quantity in before
    }
    assert {row.leave_balance_bucket_id for row in usages} == {
        bucket_id for _allocation_id, bucket_id, _quantity in before
    }
    assert sum(row.reserved_delta for row in usages) == -ONE
    assert sum(row.used_delta for row in usages) == ONE
    assert all(
        row.expired_delta == ZERO
        and row.credited_delta == ZERO
        and row.transferred_delta == ZERO
        and row.written_off_delta == ZERO
        for row in usages
    )
    assert [
        (day.leave_date, day.session, day.quantity, day.blocks_calendar)
        for day in _days(db, submitted.leave_request_code)
    ] == day_shape
    actions = _actions(db, submitted.leave_request_code, "approve")
    assert len(actions) == 1
    assert actions[0].actor_user_id == manager.user_id
    assert actions[0].comment is None
    assert actions[0].reason is None
    events = _events(db, employee.job_code, "leave_approved")
    assert len(events) == 1
    assert events[0].idempotency_key == f"leave_approved:{submitted.leave_request_code}"
    assert events[0].payload["recipient_user_ids"] == [str(employee.user_id)]
    assert "hr_admin_user_ids" not in events[0].payload
    assert "hr_reviewer_user_ids" not in events[0].payload
    assert _notifications(db, submitted.leave_request_code) == []


def test_wrong_manager_is_refused(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    stranger = _user(db)

    with pytest.raises(DecisionForbidden) as caught:
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=stranger.user_id,
            actor_kind="manager",
            decision="approve",
        )

    assert caught.value.status_code == 403
    assert db.get(nc_leave_request, submitted.leave_request_code).status == "pending"
    assert _movements(db, employee.job_code, "usage") == []


def test_manager_cannot_decide_an_hr_routed_request(db):
    employee, _approver, _reviewer_user, submitted = _office(db, manager=False)
    stranger = _user(db)

    with pytest.raises(DecisionForbidden) as caught:
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=stranger.user_id,
            actor_kind="manager",
            decision="approve",
        )

    assert caught.value.status_code == 403
    assert "routed to HR" in str(caught.value)
    assert db.get(nc_leave_request, submitted.leave_request_code).status == "pending"
    assert _movements(db, employee.job_code, "usage") == []


def test_hr_cannot_approve_a_manager_routed_request(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    reviewer = _reviewer(db)

    with pytest.raises(DecisionForbidden) as caught:
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=reviewer.user_id,
            actor_kind="hr",
            decision="approve",
            comment="HR must not override the manager",
        )

    assert caught.value.status_code == 403
    assert "routed to HR" in str(caught.value)
    assert db.get(nc_leave_request, submitted.leave_request_code).status == "pending"
    assert _movements(db, employee.job_code, "usage") == []


def test_sole_hr_admin_can_self_approve_only_with_reason(db):
    employee = _employee(db)
    employee_user = db.get(nc_user, employee.user_id)
    employee_user.accessLevel = 5
    _policy(db)
    _credit(db, employee)
    submitted = _submit(db, employee)

    with pytest.raises(DecisionForbidden, match="reason is required"):
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            actor_kind="hr",
            decision="approve",
        )

    with pytest.raises(DecisionForbidden, match="cannot be used to reject"):
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            actor_kind="hr",
            decision="reject",
            reason="I reject my own request",
        )

    decision = decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        actor_kind="hr",
        decision="approve",
        reason="Sole active HR Admin; no reporting manager or alternate reviewer",
    )

    assert decision.applied is True
    assert decision.status == "approved"
    actions = _actions(db, submitted.leave_request_code, "approve")
    assert len(actions) == 1
    assert actions[0].actor_kind == "hr"
    assert actions[0].actor_user_id == employee.user_id
    assert actions[0].reason == (
        "Sole active HR Admin; no reporting manager or alternate reviewer"
    )
    assert decision.decided_at is not None
    assert _balance(db, employee.job_code).used_quantity == ONE


def test_hr_owner_cannot_self_approve_when_another_hr_exists(db):
    employee = _employee(db)
    employee_user = db.get(nc_user, employee.user_id)
    employee_user.accessLevel = 5
    alternate_reviewer = _reviewer(db)
    _policy(db)
    _credit(db, employee)
    submitted = _submit(db, employee)

    with pytest.raises(DecisionForbidden, match="another active HR Admin"):
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=employee.user_id,
            actor_kind="hr",
            decision="approve",
            reason="Should not be allowed",
        )

    decision = decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=alternate_reviewer.user_id,
        actor_kind="hr",
        decision="approve",
    )

    assert decision.applied is True
    action = _actions(db, submitted.leave_request_code, "approve")[0]
    assert action.actor_user_id == alternate_reviewer.user_id
    assert action.actor_kind == "hr"


def test_hr_can_approve_and_reject_hr_routed_requests(db):
    _policy(db)
    employee = _employee(db)
    reviewer = _reviewer(db)
    _credit(db, employee)
    monday = _submit(db, employee, start_date=MONDAY, end_date=MONDAY)
    tuesday = _submit(
        db,
        employee,
        start_date=TUESDAY,
        end_date=TUESDAY,
        submitted_at=_at(TUESDAY),
    )

    approved = decide(
        db,
        leave_request_code=monday.leave_request_code,
        actor_user_id=reviewer.user_id,
        actor_kind="hr",
        decision="approve",
    )
    rejected = decide(
        db,
        leave_request_code=tuesday.leave_request_code,
        actor_user_id=reviewer.user_id,
        actor_kind="hr",
        decision="reject",
        reason="not covered",
    )

    assert approved.status == "approved"
    assert rejected.status == "rejected"
    approval = _events(db, employee.job_code, "leave_approved")[0]
    rejection = _events(db, employee.job_code, "leave_rejected")[0]
    assert str(reviewer.user_id) in approval.payload["hr_admin_user_ids"]
    assert str(employee.user_id) in approval.payload["recipient_user_ids"]
    assert str(reviewer.user_id) in rejection.payload["hr_admin_user_ids"]
    assert all(
        day.blocks_calendar is True for day in _days(db, monday.leave_request_code)
    )
    assert all(
        day.blocks_calendar is False for day in _days(db, tuesday.leave_request_code)
    )
    assert _notifications(db, monday.leave_request_code) == []
    assert _notifications(db, tuesday.leave_request_code) == []


def test_inactive_or_non_reviewer_hr_actor_is_refused(db):
    employee, _manager, _reviewer_user, submitted = _office(db, manager=True)
    inactive = _reviewer(db, active=False)
    privileged = _user(db, access_level=3)

    for actor in (inactive, privileged):
        with pytest.raises(DecisionForbidden) as caught:
            decide(
                db,
                leave_request_code=submitted.leave_request_code,
                actor_user_id=actor.user_id,
                actor_kind="hr",
                decision="approve",
            )
        assert caught.value.status_code == 403

    assert db.get(nc_leave_request, submitted.leave_request_code).status == "pending"
    assert _movements(db, employee.job_code, "usage") == []
    assert _events(db, employee.job_code, "leave_approved") == []


def test_rejection_requires_reason_and_releases_reservations(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    before = _signature(db, employee.job_code)
    credited = _balance(db, employee.job_code).credited_quantity

    with pytest.raises(DecisionError) as missing:
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=manager.user_id,
            actor_kind="manager",
            decision="reject",
            reason="  ",
        )

    assert missing.value.status_code == 422
    assert db.get(nc_leave_request, submitted.leave_request_code).status == "pending"
    assert _movements(db, employee.job_code, "reservation_release") == []

    decision = decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="reject",
        reason="dates conflict",
    )

    assert decision.applied is True
    assert decision.status == "rejected"
    balance = _balance(db, employee.job_code)
    assert balance.reserved_quantity == ZERO
    assert balance.used_quantity == ZERO
    assert balance.expired_quantity == ZERO
    assert balance.credited_quantity == credited
    assert balance.available_quantity == credited
    releases = _movements(db, employee.job_code, "reservation_release")
    assert {row.idempotency_key for row in releases} == {
        f"release-reserved:{allocation_id}"
        for allocation_id, _bucket_id, _quantity in before
    }
    assert sum(row.reserved_delta for row in releases) == -ONE
    assert all(row.expired_delta == ZERO and row.used_delta == ZERO for row in releases)
    assert _signature(db, employee.job_code) == before
    assert all(
        day.blocks_calendar is False for day in _days(db, submitted.leave_request_code)
    )
    assert _actions(db, submitted.leave_request_code, "reject")[0].reason == "dates conflict"
    assert len(_events(db, employee.job_code, "leave_rejected")) == 1


def test_second_decision_is_a_no_op(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    first = decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="approve",
    )
    usage_ids = {
        row.leave_transaction_id for row in _movements(db, employee.job_code, "usage")
    }
    action_ids = {
        row.leave_request_action_id
        for row in _actions(db, submitted.leave_request_code, "approve")
    }
    event_ids = {
        row.outbox_id for row in _events(db, employee.job_code, "leave_approved")
    }

    second = decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="reject",
        reason="changed my mind",
    )

    assert first.applied is True
    assert second.applied is False
    assert second.status == "approved"
    assert second.leave_request_action_id is None
    assert {
        row.leave_transaction_id for row in _movements(db, employee.job_code, "usage")
    } == usage_ids
    assert _movements(db, employee.job_code, "reservation_release") == []
    assert {
        row.leave_request_action_id
        for row in _actions(db, submitted.leave_request_code, "approve")
    } == action_ids
    assert _actions(db, submitted.leave_request_code, "reject") == []
    assert {
        row.outbox_id for row in _events(db, employee.job_code, "leave_approved")
    } == event_ids
    assert _events(db, employee.job_code, "leave_rejected") == []
    assert _balance(db, employee.job_code).used_quantity == ONE


def test_hr_reversal_restores_the_original_buckets(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    reviewer = _reviewer(db)
    before = _signature(db, employee.job_code)
    decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="approve",
    )
    approval_ids = {
        row.leave_request_action_id
        for row in _actions(db, submitted.leave_request_code, "approve")
    }

    decision = reverse_approval(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=reviewer.user_id,
        reason="approval was mistaken",
    )

    assert decision.applied is True
    assert decision.status == "rejected"
    assert decision.action_type == "hr_reverse"
    assert {
        row.leave_request_action_id
        for row in _actions(db, submitted.leave_request_code, "approve")
    } == approval_ids
    reversals = _actions(db, submitted.leave_request_code, "hr_reverse")
    assert len(reversals) == 1
    assert reversals[0].reason == "approval was mistaken"
    assert reversals[0].actor_kind == "hr"
    assert _signature(db, employee.job_code) == before
    restorations = _movements(db, employee.job_code, "restoration")
    assert {row.idempotency_key for row in restorations} == {
        f"restore-used:{allocation_id}" for allocation_id, _bucket_id, _quantity in before
    }
    assert {row.leave_balance_bucket_id for row in restorations} == {
        bucket_id for _allocation_id, bucket_id, _quantity in before
    }
    assert sum(row.used_delta for row in restorations) == -ONE
    assert all(row.expired_delta == ZERO and row.reserved_delta == ZERO for row in restorations)
    balance = _balance(db, employee.job_code)
    assert balance.used_quantity == ZERO
    assert balance.reserved_quantity == ZERO
    assert balance.expired_quantity == ZERO
    assert balance.available_quantity == Decimal("2.0000")
    assert all(
        day.blocks_calendar is False for day in _days(db, submitted.leave_request_code)
    )
    event = _events(db, employee.job_code, "leave_hr_override")[0]
    assert event.idempotency_key == f"leave_hr_override:{reversals[0].leave_request_action_id}"
    assert event.payload["recipient_user_ids"] == [
        str(employee.user_id),
        str(manager.user_id),
    ]
    assert _notifications(db, submitted.leave_request_code) == []


def test_hr_reversal_after_expiry_does_not_restore_available_quantity(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    reviewer = _reviewer(db)
    bucket = _bucket(db, employee.job_code)
    post_transaction(
        db,
        LedgerPost(
            entry_type="expiry",
            idempotency_key=f"expiry-test:{bucket.leave_balance_bucket_id}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            expired_delta=ONE,
        ),
    )
    bucket.expiry_processed_at = datetime.now(timezone.utc)
    db.flush()
    decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="approve",
    )
    approved = _balance(db, employee.job_code)
    assert approved.used_quantity == ONE
    assert approved.expired_quantity == ONE
    assert approved.available_quantity == ZERO

    reverse_approval(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=reviewer.user_id,
        reason="reverse after expiry",
    )

    balance = _balance(db, employee.job_code)
    restored = _bucket(db, employee.job_code)
    assert balance.used_quantity == ZERO
    assert balance.reserved_quantity == ZERO
    assert balance.expired_quantity == Decimal("2.0000")
    assert balance.available_quantity == ZERO
    assert restored.available_quantity == ZERO
    assert sum(
        row.expired_delta for row in _movements(db, employee.job_code, "restoration")
    ) == ONE
    assert {
        row.idempotency_key for row in _movements(db, employee.job_code, "restoration")
    } == {
        f"restore-used:{row.leave_allocation_id}"
        for row in _allocations(db, employee.job_code)
    }


def test_hr_cannot_reverse_a_rejected_request(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    reviewer = _reviewer(db)
    decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="reject",
        reason="no",
    )

    with pytest.raises(DecisionConflict) as caught:
        reverse_approval(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=reviewer.user_id,
            reason="try again",
        )

    assert caught.value.status_code == 409
    assert db.get(nc_leave_request, submitted.leave_request_code).status == "rejected"
    assert _movements(db, employee.job_code, "restoration") == []
    assert _actions(db, submitted.leave_request_code, "hr_reverse") == []
    assert _events(db, employee.job_code, "leave_hr_override") == []


def test_non_hr_cannot_reverse_and_reason_is_required(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    decide(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager.user_id,
        actor_kind="manager",
        decision="approve",
    )

    with pytest.raises(DecisionForbidden) as forbidden:
        reverse_approval(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=manager.user_id,
            reason="manager reversal",
        )
    assert forbidden.value.status_code == 403

    reviewer = _reviewer(db)
    with pytest.raises(DecisionError) as missing:
        reverse_approval(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=reviewer.user_id,
            reason=" ",
        )
    assert missing.value.status_code == 422
    assert db.get(nc_leave_request, submitted.leave_request_code).status == "approved"
    assert _movements(db, employee.job_code, "restoration") == []
    assert _balance(db, employee.job_code).used_quantity == ONE


def test_mid_decision_failure_rolls_back_the_savepoint(db, monkeypatch):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)

    def _stop(*_args, **_kwargs):
        raise RuntimeError("stop")

    monkeypatch.setattr("services.leave.decision_service.post_transaction", _stop)
    calls, commit, rollback = _guard(db)
    try:
        with pytest.raises(RuntimeError, match="stop"):
            decide(
                db,
                leave_request_code=submitted.leave_request_code,
                actor_user_id=manager.user_id,
                actor_kind="manager",
                decision="approve",
            )
        assert calls == []
    finally:
        db.commit = commit
        db.rollback = rollback

    stored = db.get(nc_leave_request, submitted.leave_request_code)
    db.refresh(stored)
    assert stored.status == "pending"
    assert stored.decided_at is None
    assert db.get(nc_EmployeeDetails, employee.job_code) is not None
    assert _actions(db, submitted.leave_request_code, "approve") == []
    assert _movements(db, employee.job_code, "usage") == []
    assert _events(db, employee.job_code, "leave_approved") == []
    assert all(
        day.blocks_calendar is True for day in _days(db, submitted.leave_request_code)
    )
    balance = _balance(db, employee.job_code)
    assert balance.reserved_quantity == ONE
    assert balance.used_quantity == ZERO


def test_missing_session_allocation_rolls_back_the_decision(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    allocation = _allocations(db, employee.job_code)[0]
    db.execute(
        delete(nc_leave_transaction).where(
            nc_leave_transaction.leave_allocation_id == allocation.leave_allocation_id
        )
    )
    db.delete(allocation)
    db.flush()
    reserved = _balance(db, employee.job_code).reserved_quantity

    with pytest.raises(DecisionError) as caught:
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=manager.user_id,
            actor_kind="manager",
            decision="approve",
        )

    assert caught.value.status_code == 422
    assert "no allocation" in str(caught.value)
    _assert_decision_unchanged(db, employee, submitted, reserved)


def test_partial_session_allocation_rolls_back_the_decision(db):
    employee, manager, _reviewer_user, submitted = _office(db, manager=True)
    allocation = _allocations(db, employee.job_code)[0]
    allocation.quantity = Decimal("0.2500")
    db.flush()
    reserved = _balance(db, employee.job_code).reserved_quantity

    with pytest.raises(DecisionError) as caught:
        decide(
            db,
            leave_request_code=submitted.leave_request_code,
            actor_user_id=manager.user_id,
            actor_kind="manager",
            decision="approve",
        )

    assert caught.value.status_code == 422
    assert "do not match the session" in str(caught.value)
    _assert_decision_unchanged(db, employee, submitted, reserved)
    assert allocation.quantity == Decimal("0.2500")
    assert _movements(db, employee.job_code, "usage") == []


def _assert_decision_unchanged(session, employee, submitted, reserved: Decimal) -> None:
    stored = session.get(nc_leave_request, submitted.leave_request_code)
    session.refresh(stored)
    assert stored.status == "pending"
    assert stored.decided_at is None
    assert _actions(session, submitted.leave_request_code, "approve") == []
    assert _movements(session, employee.job_code, "usage") == []
    assert _events(session, employee.job_code, "leave_approved") == []
    assert all(
        day.blocks_calendar is True
        for day in _days(session, submitted.leave_request_code)
    )
    balance = _balance(session, employee.job_code)
    assert balance.reserved_quantity == reserved
    assert balance.used_quantity == ZERO


def test_concurrent_decisions_post_one_usage(postgres_engine):
    current = postgres_engine.connect()
    try:
        assert current.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
    finally:
        current.close()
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
    results: dict[str, object] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            results["first"] = decide(
                session,
                leave_request_code=identity["request_code"],
                actor_user_id=identity["manager_id"],
                actor_kind="manager",
                decision="approve",
            )
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding decision was not released")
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
            errors.append(TimeoutError("the holding decision did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        waiter_starting.set()
        try:
            results["second"] = decide(
                session,
                leave_request_code=identity["request_code"],
                actor_user_id=identity["manager_id"],
                actor_kind="manager",
                decision="approve",
            )
            session.commit()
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
        first = results["first"]
        second = results["second"]
        assert first.applied is True
        assert second.applied is False
        assert second.status == "approved"
        session, connection = _connected(postgres_engine)
        try:
            usages = _movements(session, identity["job_code"], "usage")
            assert {row.idempotency_key for row in usages} == {
                f"usage:{allocation_id}" for allocation_id in identity["allocation_ids"]
            }
            assert len(_events(session, identity["job_code"], "leave_approved")) == 1
            assert len(_actions(session, identity["request_code"], "approve")) == 1
            balance = _balance(session, identity["job_code"])
            assert balance.reserved_quantity == ZERO
            assert balance.used_quantity == ONE
        finally:
            session.close()
            connection.close()
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_seed(postgres_engine, identity)


def test_deactivated_reviewer_cannot_decide_after_the_lock(postgres_engine):
    _prepare_decision_tables(postgres_engine)
    identity = _seed_hr_pending(postgres_engine)
    try:
        lock_row, error = _race_deactivated_reviewer(
            postgres_engine,
            identity,
            lambda session: decide(
                session,
                leave_request_code=identity["request_code"],
                actor_user_id=identity["other_id"],
                actor_kind="hr",
                decision="approve",
            ),
            DecisionForbidden,
        )
        _assert_reviewer_wait(lock_row)
        assert error.status_code == 403
        session, connection = _connected(postgres_engine)
        try:
            stored = session.get(nc_leave_request, identity["request_code"])
            assert stored.status == "pending"
            assert _movements(session, identity["job_code"], "usage") == []
            assert _events(session, identity["job_code"], "leave_approved") == []
            assert _events(session, identity["job_code"], "leave_rejected") == []
            assert _actions(session, identity["request_code"], "approve") == []
            other = session.get(nc_user, identity["other_id"])
            assert other.accessLevel == 1
        finally:
            session.close()
            connection.close()
    finally:
        _delete_seed(postgres_engine, identity)


def test_deactivated_reviewer_cannot_reverse_after_the_lock(postgres_engine):
    _prepare_decision_tables(postgres_engine)
    identity = _seed_hr_approved(postgres_engine)
    try:
        lock_row, error = _race_deactivated_reviewer(
            postgres_engine,
            identity,
            lambda session: reverse_approval(
                session,
                leave_request_code=identity["request_code"],
                actor_user_id=identity["other_id"],
                reason="approval was recorded in error",
            ),
            DecisionForbidden,
        )
        _assert_reviewer_wait(lock_row)
        assert error.status_code == 403
        session, connection = _connected(postgres_engine)
        try:
            stored = session.get(nc_leave_request, identity["request_code"])
            assert stored.status == "approved"
            assert _movements(session, identity["job_code"], "restoration") == []
            assert _events(session, identity["job_code"], "leave_hr_override") == []
            assert _actions(session, identity["request_code"], "hr_reverse") == []
            other = session.get(nc_user, identity["other_id"])
            assert other.accessLevel == 1
        finally:
            session.close()
            connection.close()
    finally:
        _delete_seed(postgres_engine, identity)


def _prepare_decision_tables(engine) -> None:
    with engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
        for model in (
            nc_leave_outbox,
            nc_notification,
                    nc_company_holiday,
        ):
            model.__table__.create(connection, checkfirst=True)


def _seed_hr_pending(engine) -> dict:
    return _seed_hr_request(engine, approve=False)


def _seed_hr_approved(engine) -> dict:
    return _seed_hr_request(engine, approve=True)


def _seed_hr_request(engine, *, approve: bool) -> dict:
    session, connection = _connected(engine)
    try:
        policy = _policy(session)
        employee = _employee(session)
        manager = _user(session)
        actor = _reviewer(session)
        other = _reviewer(session)
        _credit(session, employee)
        submitted = _submit(session, employee, manager)
        if approve:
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
            "manager_id": manager.user_id,
            "user_ids": (
                employee.user_id,
                manager.user_id,
                actor.user_id,
                other.user_id,
            ),
            "policy_id": policy.leave_policy_id,
            "request_code": submitted.leave_request_code,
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
    """Poll until the second decision is blocked on the open request-row lock.

    PostgreSQL reports that wait as an ungranted ``transactionid`` ShareLock
    on the holder's transaction. The holder's ``SELECT ... FOR UPDATE`` leaves
    a granted ``RowShareLock`` on ``nc_leave_request`` until it commits.
    ``pg_stat_activity.query`` is truncated before the ``FOR UPDATE`` clause,
    so the waiting statement is identified by its request-table select list.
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
            "second decision did not wait on the open nc_leave_request row lock",
            pytrace=False,
        )
    finally:
        connection.close()


def _connected(engine) -> tuple[Session, object]:
    """Open a session that owns its transaction.

    A statement on the connection before the session begins an outer
    transaction that ``Session.commit()`` does not finish.
    """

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
        manager = _user(session)
        _credit(session, employee)
        submitted = _submit(session, employee, manager)
        identity = {
            "job_code": employee.job_code,
            "manager_id": manager.user_id,
            "user_ids": (employee.user_id, manager.user_id),
            "policy_id": policy.leave_policy_id,
            "request_code": submitted.leave_request_code,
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
