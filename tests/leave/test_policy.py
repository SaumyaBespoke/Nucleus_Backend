"""HR reviewer, policy, and holiday maintenance on nucleus_alembic_scratch.

PostgreSQL tests use ``postgres_db`` except the concurrency tests, which
commit through ``postgres_engine`` and delete only the rows they inserted.
Both check ``current_database()`` before writing.
"""

import itertools
import threading
import time
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_hr_reviewer, nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import nc_leave_request
from models.user import nc_user
from schemas.leave_hr import PolicyPatchBody
from services.leave.accrual_service import allocate_upfront
from services.leave.identity import EmployeeNotFound
from services.leave.policy_service import (
    PolicyConflict,
    PolicyError,
    PolicyForbidden,
    PolicyNotFound,
    add_holiday,
    add_hr_reviewer,
    correct_holiday,
    list_hr_reviewers,
    deactivate_hr_reviewer,
    get_current_policy,
    open_next_policy,
    reactivate_hr_reviewer,
    set_employment_dates,
    set_joining_date,
    update_current_policy,
)
from services.leave.request_service import submit_request

_CODES = itertools.count(250000)
SEVEN = Decimal("7.0000")
SIXTEEN = Decimal("16.0000")
EIGHTEEN = Decimal("18.0000")
THIRTY = Decimal("30.0000")
YEAR = 2026
NEXT = date(2027, 1, 1)
MONDAY = date(2026, 3, 2)
REPUBLIC = date(2026, 1, 26)
CORRECTED = date(2026, 1, 27)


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


def _user(session, *, access_level: int = 1, deleted: bool = False) -> nc_user:
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=access_level,
        status=1,
        deleted=deleted,
    )
    session.add(user)
    session.flush()
    return user


def _reviewer(session, user: nc_user | None = None) -> nc_user:
    owner = user if user is not None else _user(session)
    session.add(
        nc_leave_hr_reviewer(user_id=owner.user_id, is_active=True, created_by=None)
    )
    session.flush()
    return owner


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Policy",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    employee.date_of_joining = date(YEAR, 1, 1)
    return employee


def _policy(session, actor: nc_user | None = None) -> nc_leave_policy:
    policy = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(YEAR, 1, 1),
        leave_year_start_month=1,
        leave_year_start_day=1,
        saturday_is_weekend=True,
        sunday_is_weekend=True,
        retroactive_window_days=7,
        created_by=None if actor is None else actor.user_id,
    )
    session.add(policy)
    session.flush()
    specs = (
        ("CL", SEVEN, "upfront", "year_start", False, None, 1),
        ("SL", SEVEN, "upfront", "year_start", False, None, 2),
        ("EL", SIXTEEN, "monthly", "month_end", True, THIRTY, 3),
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


def _entitlements(el: Decimal = SIXTEEN) -> dict[str, Decimal]:
    return {"CL": SEVEN, "SL": SEVEN, "EL": el}


def test_reviewer_add_deactivate_and_reactivate_keep_one_row(db):
    actor = _reviewer(db)
    member = _user(db, access_level=3)
    added = add_hr_reviewer(db, actor_user_id=actor.user_id, user_id=member.user_id)
    assert added.is_active is True
    assert added.created_by == actor.user_id
    assert added.user_id == member.user_id

    inactive = deactivate_hr_reviewer(
        db, actor_user_id=actor.user_id, user_id=member.user_id
    )
    active = reactivate_hr_reviewer(
        db, actor_user_id=actor.user_id, user_id=member.user_id
    )

    rows = list(
        db.scalars(
            select(nc_leave_hr_reviewer).where(
                nc_leave_hr_reviewer.user_id == member.user_id
            )
        ).all()
    )
    assert inactive.is_active is False
    assert active.is_active is True
    assert active.created_by == actor.user_id
    assert len(rows) == 1
    assert rows[0].is_active is True
    assert rows[0].created_by == actor.user_id


def test_duplicate_membership_and_unknown_user_are_refused(db):
    actor = _reviewer(db)
    member = _user(db)
    deleted = _user(db, deleted=True)
    add_hr_reviewer(db, actor_user_id=actor.user_id, user_id=member.user_id)

    with pytest.raises(PolicyConflict, match="already exists"):
        add_hr_reviewer(db, actor_user_id=actor.user_id, user_id=member.user_id)
    with pytest.raises(PolicyNotFound, match="user does not exist"):
        add_hr_reviewer(db, actor_user_id=actor.user_id, user_id=uuid.uuid4())
    with pytest.raises(PolicyError, match="not eligible"):
        add_hr_reviewer(db, actor_user_id=actor.user_id, user_id=deleted.user_id)
    with pytest.raises(PolicyNotFound, match="reviewer does not exist"):
        reactivate_hr_reviewer(
            db, actor_user_id=actor.user_id, user_id=deleted.user_id
        )

    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_hr_reviewer)
            .where(nc_leave_hr_reviewer.user_id == member.user_id)
        )
        == 1
    )


def test_reviewer_list_is_ordered_and_locks_only_the_actor(db):
    actor = _reviewer(db)
    other = _reviewer(db)
    inactive = _reviewer(db)
    db.get(nc_leave_hr_reviewer, inactive.user_id).is_active = False
    db.flush()
    outsider = _user(db, access_level=3)

    listed = list_hr_reviewers(db, actor_user_id=actor.user_id)

    assert [row.user_id for row in listed] == sorted(row.user_id for row in listed)
    assert {row.user_id for row in listed} == {
        actor.user_id,
        other.user_id,
        inactive.user_id,
    }
    assert next(row for row in listed if row.user_id == inactive.user_id).is_active is False
    with pytest.raises(PolicyForbidden):
        list_hr_reviewers(db, actor_user_id=outsider.user_id)
    with pytest.raises(PolicyForbidden):
        list_hr_reviewers(db, actor_user_id=inactive.user_id)


def test_non_reviewer_is_forbidden_regardless_of_access_level(db):
    actor = _reviewer(db)
    outsider = _user(db, access_level=3)
    with pytest.raises(PolicyForbidden, match="active HR reviewer"):
        add_hr_reviewer(db, actor_user_id=outsider.user_id, user_id=actor.user_id)
    assert outsider.accessLevel == 3


def test_last_active_reviewer_cannot_be_deactivated(db):
    actor = _reviewer(db)
    with pytest.raises(PolicyConflict, match="last active reviewer"):
        deactivate_hr_reviewer(db, actor_user_id=actor.user_id, user_id=actor.user_id)

    row = db.get(nc_leave_hr_reviewer, actor.user_id)
    assert row.is_active is True


def test_current_policy_can_be_read_and_the_next_january_opens(db):
    actor = _reviewer(db)
    current = _policy(db, actor)
    opened_view = get_current_policy(db, actor_user_id=actor.user_id)
    assert opened_view.leave_policy_id == current.leave_policy_id
    assert opened_view.effective_to is None
    assert {item.type_code: item.annual_entitlement for item in opened_view.types}[
        "EL"
    ] == SIXTEEN

    opened = open_next_policy(
        db,
        actor_user_id=actor.user_id,
        effective_from=NEXT,
        entitlements=_entitlements(EIGHTEEN),
        saturday_is_weekend=True,
        sunday_is_weekend=True,
    )
    db.refresh(current)
    assert current.effective_to == date(YEAR, 12, 31)
    assert current.saturday_is_weekend is True
    assert current.retroactive_window_days == 7
    assert opened.effective_from == NEXT
    assert opened.effective_to is None
    assert opened.expiry_notice_lead_days is None
    assert opened.approval_reminder_after_days is None
    assert opened.outbox_max_attempts is None
    assert opened.outbox_backoff_seconds is None
    assert opened.version_number == current.version_number + 1
    old_el = db.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == current.leave_policy_id,
            nc_leave_type.type_code == "EL",
        )
    ).one()
    assert old_el.annual_entitlement == SIXTEEN
    assert {item.type_code: item.annual_entitlement for item in opened.types}["EL"] == (
        EIGHTEEN
    )


def test_duplicate_or_overlapping_policy_versions_are_rejected(db):
    actor = _reviewer(db)
    current = _policy(db, actor)
    with pytest.raises(PolicyConflict, match="1 January"):
        open_next_policy(
            db,
            actor_user_id=actor.user_id,
            effective_from=date(YEAR, 6, 1),
            entitlements=_entitlements(),
            saturday_is_weekend=True,
            sunday_is_weekend=True,
        )
    with pytest.raises(PolicyConflict, match="next 1 January"):
        open_next_policy(
            db,
            actor_user_id=actor.user_id,
            effective_from=date(2028, 1, 1),
            entitlements=_entitlements(),
            saturday_is_weekend=True,
            sunday_is_weekend=True,
        )
    open_next_policy(
        db,
        actor_user_id=actor.user_id,
        effective_from=NEXT,
        entitlements=_entitlements(),
        saturday_is_weekend=False,
        sunday_is_weekend=True,
    )
    with pytest.raises(PolicyConflict, match="next 1 January"):
        open_next_policy(
            db,
            actor_user_id=actor.user_id,
            effective_from=NEXT,
            entitlements=_entitlements(),
            saturday_is_weekend=True,
            sunday_is_weekend=True,
        )

    db.refresh(current)
    versions = db.scalars(select(nc_leave_policy.effective_from)).all()
    assert current.effective_to == date(YEAR, 12, 31)
    assert set(versions) == {date(YEAR, 1, 1), NEXT}


def test_operational_patch_cannot_change_el_entitlement(db):
    actor = _reviewer(db)
    current = _policy(db, actor)
    with pytest.raises(PolicyError, match="annual_entitlement"):
        update_current_policy(
            db,
            actor_user_id=actor.user_id,
            changes={"annual_entitlement": EIGHTEEN, "saturday_is_weekend": False},
        )
    patched = update_current_policy(
        db,
        actor_user_id=actor.user_id,
        changes={
            "expiry_notice_lead_days": [30, 7],
            "approval_reminder_after_days": 3,
            "outbox_max_attempts": 4,
            "outbox_backoff_seconds": 15,
        },
    )

    db.refresh(current)
    el = db.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == current.leave_policy_id,
            nc_leave_type.type_code == "EL",
        )
    ).one()
    assert el.annual_entitlement == SIXTEEN
    assert current.saturday_is_weekend is True
    assert current.sunday_is_weekend is True
    assert current.retroactive_window_days == 7
    assert current.leave_policy_id == patched.leave_policy_id
    assert patched.expiry_notice_lead_days == [30, 7]
    assert patched.approval_reminder_after_days == 3
    assert patched.outbox_max_attempts == 4
    assert patched.outbox_backoff_seconds == 15
    assert patched.types
    assert {item.annual_entitlement for item in patched.types if item.type_code == "EL"} == {
        SIXTEEN
    }


def test_expiry_notice_lead_days_reject_invalid_values(db):
    actor = _reviewer(db)
    current = _policy(db, actor)
    invalid = (
        True,
        30,
        "30",
        [True],
        [1.5],
        ["30"],
        [0],
        [-7],
        [30, 30],
        [30, 7, 30],
    )
    for value in invalid:
        with pytest.raises(PolicyError, match="expiry_notice_lead_days must"):
            update_current_policy(
                db,
                actor_user_id=actor.user_id,
                changes={"expiry_notice_lead_days": value},
            )
        with pytest.raises(ValidationError):
            PolicyPatchBody(expiry_notice_lead_days=value)
    db.refresh(current)
    assert current.expiry_notice_lead_days is None

    cleared = update_current_policy(
        db,
        actor_user_id=actor.user_id,
        changes={"expiry_notice_lead_days": []},
    )
    assert cleared.expiry_notice_lead_days == []
    reset = update_current_policy(
        db,
        actor_user_id=actor.user_id,
        changes={"expiry_notice_lead_days": None},
    )
    assert reset.expiry_notice_lead_days is None
    stored = update_current_policy(
        db,
        actor_user_id=actor.user_id,
        changes={"expiry_notice_lead_days": [7, 30]},
    )
    assert stored.expiry_notice_lead_days == [7, 30]
    assert PolicyPatchBody(expiry_notice_lead_days=[30, 7]).expiry_notice_lead_days == [30, 7]


def test_existing_request_keeps_its_policy_when_the_next_version_opens(db):
    actor = _reviewer(db)
    current = _policy(db, actor)
    employee = _employee(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    submitted = submit_request(
        db,
        member_id=employee.user_id,
        type_code="CL",
        start_date=MONDAY,
        end_date=MONDAY,
        portion="full",
        submitted_at=datetime(YEAR, 3, 2, 9, 0, tzinfo=timezone.utc),
    )
    request = db.get(nc_leave_request, submitted.leave_request_code)
    policy_id = request.leave_policy_id
    type_id = request.leave_type_id
    credited = db.scalars(
        select(nc_leave_balance.credited_quantity).where(
            nc_leave_balance.job_code == employee.job_code
        )
    ).all()
    movements = db.scalar(
        select(func.count())
        .select_from(nc_leave_transaction)
        .where(nc_leave_transaction.job_code == employee.job_code)
    )

    open_next_policy(
        db,
        actor_user_id=actor.user_id,
        effective_from=NEXT,
        entitlements=_entitlements(EIGHTEEN),
        saturday_is_weekend=True,
        sunday_is_weekend=True,
    )

    db.refresh(request)
    assert request.leave_policy_id == policy_id == current.leave_policy_id
    assert request.leave_type_id == type_id
    assert (
        db.scalars(
            select(nc_leave_balance.credited_quantity).where(
                nc_leave_balance.job_code == employee.job_code
            )
        ).all()
        == credited
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_transaction)
            .where(nc_leave_transaction.job_code == employee.job_code)
        )
        == movements
    )
    stored_type = db.get(nc_leave_type, type_id)
    assert stored_type.annual_entitlement == SEVEN
    assert stored_type.leave_policy_id == current.leave_policy_id


def test_reviewer_sets_joining_and_employment_dates_without_clearing_omitted_fields(db):
    actor = _reviewer(db)
    _policy(db, actor)
    employee = _employee(db)
    manager = _user(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    credited = db.scalars(
        select(nc_leave_balance.credited_quantity).where(
            nc_leave_balance.job_code == employee.job_code
        )
    ).all()
    movements = db.scalar(
        select(func.count())
        .select_from(nc_leave_transaction)
        .where(nc_leave_transaction.job_code == employee.job_code)
    )
    requests = db.scalars(
        select(nc_leave_request.leave_request_code).where(
            nc_leave_request.job_code == employee.job_code
        )
    ).all()
    calls = _watch(db)

    joining = set_joining_date(
        db,
        actor_user_id=actor.user_id,
        job_code=employee.job_code,
        date_of_joining=date(YEAR, 2, 1),
    )
    employment = set_employment_dates(
        db,
        actor_user_id=actor.user_id,
        job_code=employee.job_code,
        last_working_date=date(YEAR, 12, 31),
    )
    managed = set_employment_dates(
        db,
        actor_user_id=actor.user_id,
        job_code=employee.job_code,
        reporting_manager_user_id=manager.user_id,
    )

    assert calls == []
    assert joining.date_of_joining == date(YEAR, 2, 1)
    assert joining.last_working_date is None
    assert joining.reporting_manager_user_id is None
    assert employment.date_of_joining == date(YEAR, 2, 1)
    assert employment.last_working_date == date(YEAR, 12, 31)
    assert employment.reporting_manager_user_id is None
    assert managed.last_working_date == date(YEAR, 12, 31)
    assert managed.reporting_manager_user_id == manager.user_id
    stored = db.get(nc_EmployeeDetails, employee.job_code)
    assert stored.date_of_joining == date(YEAR, 2, 1)
    assert stored.last_working_date == date(YEAR, 12, 31)
    assert stored.reporting_manager_user_id == manager.user_id
    cleared = set_employment_dates(
        db,
        actor_user_id=actor.user_id,
        job_code=employee.job_code,
        reporting_manager_user_id=None,
    )
    assert cleared.reporting_manager_user_id is None
    assert cleared.date_of_joining == date(YEAR, 2, 1)
    assert cleared.last_working_date == date(YEAR, 12, 31)
    assert (
        db.scalars(
            select(nc_leave_balance.credited_quantity).where(
                nc_leave_balance.job_code == employee.job_code
            )
        ).all()
        == credited
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_transaction)
            .where(nc_leave_transaction.job_code == employee.job_code)
        )
        == movements
    )
    assert (
        db.scalars(
            select(nc_leave_request.leave_request_code).where(
                nc_leave_request.job_code == employee.job_code
            )
        ).all()
        == requests
    )


def test_employment_writes_reject_inactive_unknown_and_invalid_values(db):
    actor = _reviewer(db)
    employee = _employee(db)
    set_joining_date(
        db,
        actor_user_id=actor.user_id,
        job_code=employee.job_code,
        date_of_joining=date(YEAR, 3, 1),
    )
    inactive = _reviewer(db)
    membership = db.get(nc_leave_hr_reviewer, inactive.user_id)
    membership.is_active = False
    db.flush()
    outsider = _user(db, access_level=3)
    deleted_manager = _user(db, deleted=True)
    before = (
        employee.date_of_joining,
        employee.last_working_date,
        employee.reporting_manager_user_id,
    )

    with pytest.raises(PolicyForbidden) as inactive_error:
        set_joining_date(
            db,
            actor_user_id=inactive.user_id,
            job_code=employee.job_code,
            date_of_joining=date(YEAR, 4, 1),
        )
    with pytest.raises(PolicyForbidden) as outsider_error:
        set_employment_dates(
            db,
            actor_user_id=outsider.user_id,
            job_code=employee.job_code,
            last_working_date=date(YEAR, 6, 1),
            reporting_manager_user_id=actor.user_id,
        )
    with pytest.raises(EmployeeNotFound) as missing:
        set_joining_date(
            db,
            actor_user_id=actor.user_id,
            job_code=uuid.uuid4(),
            date_of_joining=date(YEAR, 4, 1),
        )
    with pytest.raises(PolicyError, match="before date_of_joining") as order:
        set_employment_dates(
            db,
            actor_user_id=actor.user_id,
            job_code=employee.job_code,
            last_working_date=date(YEAR, 2, 1),
        )
    set_employment_dates(
        db,
        actor_user_id=actor.user_id,
        job_code=employee.job_code,
        last_working_date=date(YEAR, 6, 1),
    )
    with pytest.raises(PolicyError, match="before date_of_joining") as later_joining:
        set_joining_date(
            db,
            actor_user_id=actor.user_id,
            job_code=employee.job_code,
            date_of_joining=date(YEAR, 7, 1),
        )
    set_employment_dates(
        db,
        actor_user_id=actor.user_id,
        job_code=employee.job_code,
        last_working_date=None,
    )
    assert later_joining.value.status_code == 422
    with pytest.raises(PolicyNotFound, match="user does not exist"):
        set_employment_dates(
            db,
            actor_user_id=actor.user_id,
            job_code=employee.job_code,
            reporting_manager_user_id=uuid.uuid4(),
        )
    with pytest.raises(PolicyError, match="not eligible"):
        set_employment_dates(
            db,
            actor_user_id=actor.user_id,
            job_code=employee.job_code,
            reporting_manager_user_id=deleted_manager.user_id,
        )
    with pytest.raises(PolicyError, match="must include") as omitted:
        set_employment_dates(db, actor_user_id=actor.user_id, job_code=employee.job_code)

    assert inactive_error.value.status_code == 403
    assert outsider_error.value.status_code == 403
    assert missing.value.status_code == 404
    assert order.value.status_code == 422
    assert omitted.value.status_code == 422
    db.refresh(employee)
    assert (
        employee.date_of_joining,
        employee.last_working_date,
        employee.reporting_manager_user_id,
    ) == before
    columns = db.execute(
        text(
            "SELECT table_schema, column_name "
            "FROM information_schema.columns "
            "WHERE column_name IN ("
            "'reporting_manager_user_id', 'date_of_joining', 'last_working_date'"
            ") AND table_name = 'nc_employee_details' "
            "ORDER BY table_schema, column_name"
        )
    ).all()
    assert columns == [
        ("leave_ledger_it", "date_of_joining"),
        ("leave_ledger_it", "last_working_date"),
        ("leave_ledger_it", "reporting_manager_user_id"),
    ]


def test_holiday_correction_keeps_the_original_row(db):
    actor = _reviewer(db)
    original = add_holiday(
        db,
        actor_user_id=actor.user_id,
        holiday_date=REPUBLIC,
        holiday_name="Republic Day",
    )
    other = add_holiday(
        db,
        actor_user_id=actor.user_id,
        holiday_date=date(2026, 8, 15),
        holiday_name="Independence Day",
    )
    with pytest.raises(PolicyError, match="correction_reason"):
        correct_holiday(
            db,
            actor_user_id=actor.user_id,
            holiday_id=original.holiday_id,
            holiday_date=CORRECTED,
            holiday_name="Republic Day observed",
            correction_reason="   ",
        )
    with pytest.raises(PolicyNotFound, match="holiday does not exist"):
        correct_holiday(
            db,
            actor_user_id=actor.user_id,
            holiday_id=uuid.uuid4(),
            holiday_date=CORRECTED,
            holiday_name="Republic Day observed",
            correction_reason="the office is closed on the observed day",
        )
    with pytest.raises(PolicyConflict, match="already uses that date"):
        correct_holiday(
            db,
            actor_user_id=actor.user_id,
            holiday_id=original.holiday_id,
            holiday_date=other.holiday_date,
            holiday_name="Moved",
            correction_reason="wrong date",
        )

    replacement = correct_holiday(
        db,
        actor_user_id=actor.user_id,
        holiday_id=original.holiday_id,
        holiday_date=CORRECTED,
        holiday_name="Republic Day observed",
        correction_reason="the office is closed on the observed day",
    )
    with pytest.raises(PolicyConflict, match="not current"):
        correct_holiday(
            db,
            actor_user_id=actor.user_id,
            holiday_id=original.holiday_id,
            holiday_date=date(2026, 1, 28),
            holiday_name="Again",
            correction_reason="a second correction of the same row",
        )

    stored = db.get(nc_company_holiday, original.holiday_id)
    assert stored.holiday_date == REPUBLIC
    assert stored.holiday_name == "Republic Day"
    assert stored.is_current is False
    assert stored.superseded_by == actor.user_id
    assert stored.superseded_at is not None
    assert stored.supersedes_holiday_id is None
    assert replacement.holiday_id != stored.holiday_id
    assert replacement.is_current is True
    assert replacement.supersedes_holiday_id == stored.holiday_id
    assert replacement.holiday_date == CORRECTED
    assert replacement.correction_reason == "the office is closed on the observed day"
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_company_holiday)
            .where(nc_company_holiday.holiday_id == original.holiday_id)
        )
        == 1
    )


def test_concurrent_deactivation_cannot_remove_the_last_reviewer(postgres_engine):
    with postgres_engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
        for model in (nc_leave_hr_reviewer,):
            model.__table__.create(connection, checkfirst=True)

    identity = _seed_reviewers(postgres_engine)
    holder_ready = threading.Event()
    waiter_starting = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    results: dict[str, object] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            results["first"] = deactivate_hr_reviewer(
                session,
                actor_user_id=identity["actor_id"],
                user_id=identity["other_id"],
            )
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
        session, connection = _connected(postgres_engine)
        waiter_starting.set()
        try:
            deactivate_hr_reviewer(
                session,
                actor_user_id=identity["actor_id"],
                user_id=identity["actor_id"],
            )
            session.commit()
            errors.append(AssertionError("the last reviewer was deactivated"))
        except PolicyConflict as exc:
            results["second"] = exc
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
        waiter_lock = _await_reviewer_lock(postgres_engine)
        assert waiter_lock[1] == "Lock"
        assert waiter_lock[2] == "transactionid"
        assert waiter_lock[3] == "transactionid"
        assert waiter_lock[4] == "ShareLock"
        assert waiter_lock[5] == "nc_leave_hr_reviewer"
        release_holder.set()
        holder.join(20)
        waiter.join(20)
        assert not holder.is_alive()
        assert not waiter.is_alive()
        assert errors == []
        assert results["first"].user_id == identity["other_id"]
        assert results["first"].is_active is False
        assert "last active reviewer" in str(results["second"])
        session, connection = _connected(postgres_engine)
        try:
            rows = list(
                session.scalars(
                    select(nc_leave_hr_reviewer).where(
                        nc_leave_hr_reviewer.user_id.in_(
                            (identity["actor_id"], identity["other_id"])
                        )
                    )
                ).all()
            )
            active = {row.user_id for row in rows if row.is_active is True}
            assert active == {identity["actor_id"]}
            assert len(rows) == 2
        finally:
            session.close()
            connection.close()
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_reviewers(postgres_engine, identity)


def test_deactivated_reviewer_cannot_reactivate_after_the_lock(postgres_engine):
    _prepare_reviewer_tables(postgres_engine)
    identity = _seed_reviewers(postgres_engine)
    try:
        lock_row, error = _race_while_deactivated(
            postgres_engine,
            identity,
            lambda session: reactivate_hr_reviewer(
                session,
                actor_user_id=identity["other_id"],
                user_id=identity["other_id"],
            ),
        )
        _assert_reviewer_wait(lock_row)
        assert isinstance(error, PolicyForbidden)
        session, connection = _connected(postgres_engine)
        try:
            other = session.get(nc_leave_hr_reviewer, identity["other_id"])
            actor = session.get(nc_leave_hr_reviewer, identity["actor_id"])
            assert other.is_active is False
            assert actor.is_active is True
        finally:
            session.close()
            connection.close()
    finally:
        _delete_reviewers(postgres_engine, identity)


def test_policy_mutation_waits_then_rejects_deactivated_actor(postgres_engine):
    _prepare_reviewer_tables(postgres_engine)
    identity = _seed_policy_pair(postgres_engine)
    try:
        lock_row, error = _race_while_deactivated(
            postgres_engine,
            identity,
            lambda session: update_current_policy(
                session,
                actor_user_id=identity["other_id"],
                changes={"approval_reminder_after_days": 3},
            ),
        )
        _assert_reviewer_wait(lock_row)
        assert isinstance(error, PolicyForbidden)
        session, connection = _connected(postgres_engine)
        try:
            policy = session.get(nc_leave_policy, identity["policy_id"])
            assert policy.approval_reminder_after_days is None
            assert policy.effective_to is None
            other = session.get(nc_leave_hr_reviewer, identity["other_id"])
            assert other.is_active is False
        finally:
            session.close()
            connection.close()
    finally:
        _delete_policy_pair(postgres_engine, identity)


def test_holiday_mutation_waits_then_rejects_deactivated_actor(postgres_engine):
    _prepare_reviewer_tables(postgres_engine)
    identity = _seed_reviewers(postgres_engine)
    try:
        lock_row, error = _race_while_deactivated(
            postgres_engine,
            identity,
            lambda session: add_holiday(
                session,
                actor_user_id=identity["other_id"],
                holiday_date=date(2026, 11, 18),
                holiday_name="Race Day",
            ),
        )
        _assert_reviewer_wait(lock_row)
        assert isinstance(error, PolicyForbidden)
        session, connection = _connected(postgres_engine)
        try:
            holidays = session.scalars(
                select(nc_company_holiday).where(
                    nc_company_holiday.holiday_name == "Race Day"
                )
            ).all()
            assert holidays == []
            other = session.get(nc_leave_hr_reviewer, identity["other_id"])
            assert other.is_active is False
        finally:
            session.close()
            connection.close()
    finally:
        _delete_created_holidays(postgres_engine, identity)
        _delete_reviewers(postgres_engine, identity)


def test_reviewer_list_does_not_wait_on_another_reviewer_row(postgres_engine):
    _prepare_reviewer_tables(postgres_engine)
    identity = _seed_reviewers(postgres_engine)
    holder_ready = threading.Event()
    release_holder = threading.Event()
    listed: list[tuple[uuid.UUID, ...]] = []
    errors: list[BaseException] = []

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            session.scalars(
                select(nc_leave_hr_reviewer)
                .where(nc_leave_hr_reviewer.user_id == identity["other_id"])
                .with_for_update()
            ).one()
            holder_ready.set()
            if not release_holder.wait(15):
                errors.append(TimeoutError("the other reviewer lock was not released"))
        except Exception as exc:
            errors.append(exc)
            holder_ready.set()
        finally:
            session.rollback()
            session.close()
            connection.close()

    def _list() -> None:
        if not holder_ready.wait(15):
            errors.append(TimeoutError("the other reviewer lock did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        try:
            rows = list_hr_reviewers(session, actor_user_id=identity["actor_id"])
            listed.append(tuple(row.user_id for row in rows))
            session.rollback()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            connection.close()

    holder = threading.Thread(target=_hold)
    waiter = threading.Thread(target=_list)
    try:
        holder.start()
        assert holder_ready.wait(15)
        waiter.start()
        waiter.join(5)
        assert not waiter.is_alive()
        release_holder.set()
        holder.join(15)
        assert errors == []
        assert listed == [tuple(sorted((identity["actor_id"], identity["other_id"])))]
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_reviewers(postgres_engine, identity)


def test_deactivated_reviewer_cannot_set_joining_date_after_the_lock(postgres_engine):
    _prepare_reviewer_tables(postgres_engine)
    identity = _seed_reviewers(postgres_engine)
    employee = _seed_employee(postgres_engine)
    try:
        def _set(session):
            set_joining_date(
                session,
                actor_user_id=identity["other_id"],
                job_code=employee["job_code"],
                date_of_joining=date(YEAR, 1, 15),
            )

        lock_row, error = _race_while_deactivated(postgres_engine, identity, _set)
        _assert_reviewer_wait(lock_row)
        assert isinstance(error, PolicyForbidden)
        assert error.status_code == 403
        session, connection = _connected(postgres_engine)
        try:
            stored = session.get(nc_EmployeeDetails, employee["job_code"])
            assert stored.date_of_joining is None
            assert stored.last_working_date is None
            assert stored.reporting_manager_user_id is None
            other = session.get(nc_leave_hr_reviewer, identity["other_id"])
            assert other.is_active is False
        finally:
            session.close()
            connection.close()
    finally:
        _delete_employee(postgres_engine, employee)
        _delete_reviewers(postgres_engine, identity)


def _watch(session) -> list[str]:
    calls: list[str] = []
    commit = session.commit

    def _commit(*args, **kwargs):
        calls.append("commit")
        return commit(*args, **kwargs)

    session.commit = _commit
    return calls


def _seed_employee(engine) -> dict:
    session, connection = _connected(engine)
    try:
        user = _user(session)
        employee = nc_EmployeeDetails(
            employee_code=next(_CODES),
            user_id=user.user_id,
            first_name="Dates",
            deleted=False,
        )
        session.add(employee)
        session.flush()
        identity = {"job_code": employee.job_code, "user_id": user.user_id}
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_employee(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        session.execute(
            delete(nc_EmployeeDetails).where(
                nc_EmployeeDetails.job_code == identity["job_code"]
            )
        )
        session.execute(delete(nc_user).where(nc_user.user_id == identity["user_id"]))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _prepare_reviewer_tables(engine) -> None:
    with engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
        for model in (nc_leave_hr_reviewer, nc_company_holiday):
            model.__table__.create(connection, checkfirst=True)


def _assert_reviewer_wait(lock_row) -> None:
    assert lock_row[1] == "Lock"
    assert lock_row[2] == "transactionid"
    assert lock_row[3] == "transactionid"
    assert lock_row[4] == "ShareLock"
    assert lock_row[5] == "nc_leave_hr_reviewer"


def _race_while_deactivated(engine, identity: dict, operation):
    """Deactivate ``other_id`` in an open transaction and run ``operation``.

    ``operation`` starts only after that deactivation holds the reviewer-row
    lock. The returned lock row is observed before the holder commits, so the
    operation cannot have passed its authorization check yet.
    """

    holder_ready = threading.Event()
    waiter_starting = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    caught: list[BaseException] = []

    def _hold() -> None:
        session, connection = _connected(engine)
        try:
            deactivate_hr_reviewer(
                session,
                actor_user_id=identity["actor_id"],
                user_id=identity["other_id"],
            )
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
        except PolicyForbidden as exc:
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


def _seed_policy_pair(engine) -> dict:
    session, connection = _connected(engine)
    try:
        actor = _user(session)
        other = _user(session)
        session.add(nc_leave_hr_reviewer(user_id=actor.user_id, is_active=True))
        session.add(nc_leave_hr_reviewer(user_id=other.user_id, is_active=True))
        policy = _policy(session, actor)
        session.commit()
        return {
            "actor_id": actor.user_id,
            "other_id": other.user_id,
            "policy_id": policy.leave_policy_id,
        }
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_policy_pair(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        ids = (identity["actor_id"], identity["other_id"])
        session.execute(
            delete(nc_company_holiday).where(nc_company_holiday.created_by.in_(ids))
        )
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
        session.execute(
            delete(nc_leave_hr_reviewer).where(nc_leave_hr_reviewer.user_id.in_(ids))
        )
        session.execute(delete(nc_user).where(nc_user.user_id.in_(ids)))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _await_reviewer_lock(engine) -> tuple:
    """Poll until a second transaction waits on the open reviewer-row lock."""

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
                      AND relation.relname = 'nc_leave_hr_reviewer'
                      AND blocked.query LIKE 'SELECT leave_ledger_it.nc_leave_hr_reviewer.%'
                    """
                )
            ).all()
            if rows:
                return rows[0]
            time.sleep(0.02)
        pytest.fail(
            "second deactivation did not wait on the open nc_leave_hr_reviewer row lock",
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


def _seed_reviewers(engine) -> dict:
    session, connection = _connected(engine)
    try:
        actor = _user(session)
        other = _user(session)
        session.add(
            nc_leave_hr_reviewer(user_id=actor.user_id, is_active=True, created_by=None)
        )
        session.add(
            nc_leave_hr_reviewer(user_id=other.user_id, is_active=True, created_by=None)
        )
        session.flush()
        identity = {"actor_id": actor.user_id, "other_id": other.user_id}
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_created_holidays(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        ids = (identity["actor_id"], identity["other_id"])
        session.execute(
            delete(nc_company_holiday).where(nc_company_holiday.created_by.in_(ids))
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_reviewers(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        ids = (identity["actor_id"], identity["other_id"])
        session.execute(
            delete(nc_leave_hr_reviewer).where(nc_leave_hr_reviewer.user_id.in_(ids))
        )
        session.execute(delete(nc_user).where(nc_user.user_id.in_(ids)))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()
