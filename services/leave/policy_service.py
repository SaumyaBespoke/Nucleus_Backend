"""HR policy, holiday, and reviewer maintenance.

An active ``nc_leave_hr_reviewer`` row is required. ``accessLevel`` is not
read. Reviewer membership is updated in place. A new policy version starts
on the next 1 January and does not rewrite balances, ledger rows, or the
policy stored on an existing request. The four operational columns are the
only fields a patch may change.

Holiday corrections insert a new current row. The original date and name
stay on the old row, which is marked no longer current.

The caller owns the transaction. This module does not commit or roll it
back. Joining date, last working date, and reporting manager are written
only by the employment functions. Those writes do not allocate balances or
rewrite ledger rows, requests, or request snapshots.

Authorization locks the acting reviewer's membership row and reads
``is_active`` again after that lock. Membership changes lock every reviewer
row in ``user_id`` order in one statement, then recheck the actor. The actor
row is not locked before that ordered set, so two membership transactions
cannot deadlock. A policy, holiday, employment, or read locks only the actor
row, then the resource it changes.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_hr_reviewer
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.user import nc_user
from services.leave.identity import EmployeeNotFound

class _Omitted:
    """Marks an employment argument the caller did not supply."""


_OMITTED = _Omitted()
_ZERO = Decimal("0.0000")
_FOUR_PLACES = Decimal("0.0001")
_TYPES = ("CL", "SL", "EL")
_OPERATIONAL = (
    "expiry_notice_lead_days",
    "approval_reminder_after_days",
    "outbox_max_attempts",
    "outbox_backoff_seconds",
)


class PolicyError(ValueError):
    """The policy operation was refused."""

    status_code = 422


class PolicyForbidden(PolicyError):
    """The caller is not an active HR reviewer."""

    status_code = 403


class PolicyNotFound(PolicyError):
    """The policy, holiday, user, or reviewer does not exist."""

    status_code = 404


class PolicyConflict(PolicyError):
    """The change duplicates or overlaps an existing row."""

    status_code = 409


@dataclass(frozen=True, slots=True)
class ReviewerRecord:
    """One HR reviewer membership row."""

    user_id: uuid.UUID
    is_active: bool
    created_by: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class LeaveTypeRecord:
    """One leave type on a policy version."""

    leave_type_id: uuid.UUID
    type_code: str
    annual_entitlement: Decimal


@dataclass(frozen=True, slots=True)
class PolicyRecord:
    """One policy version and its three leave types."""

    leave_policy_id: uuid.UUID
    version_number: int
    effective_from: date
    effective_to: date | None
    saturday_is_weekend: bool
    sunday_is_weekend: bool
    retroactive_window_days: int
    expiry_notice_lead_days: list | None
    approval_reminder_after_days: int | None
    outbox_max_attempts: int | None
    outbox_backoff_seconds: int | None
    types: tuple[LeaveTypeRecord, ...]


@dataclass(frozen=True, slots=True)
class EmploymentRecord:
    """Employment dates and reporting manager stored on one employee."""

    job_code: uuid.UUID
    date_of_joining: date | None
    last_working_date: date | None
    reporting_manager_user_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class HolidayRecord:
    """One company holiday row."""

    holiday_id: uuid.UUID
    holiday_date: date
    holiday_name: str
    is_current: bool
    supersedes_holiday_id: uuid.UUID | None
    correction_reason: str | None


def list_hr_reviewers(
    session: Session, *, actor_user_id: uuid.UUID
) -> tuple[ReviewerRecord, ...]:
    """Return every reviewer row, including inactive membership.

    Only the acting reviewer's membership row is locked. The listing itself
    is an ordinary read in ``user_id`` order. Membership changes still lock
    the full set in that order and do not start by locking one actor row.
    """

    _lock_active_reviewer(session, actor_user_id)
    rows = session.scalars(
        select(nc_leave_hr_reviewer)
        .order_by(nc_leave_hr_reviewer.user_id)
        .execution_options(populate_existing=True)
    ).all()
    return tuple(_reviewer_record(row) for row in rows)


def add_hr_reviewer(
    session: Session, *, actor_user_id: uuid.UUID, user_id: uuid.UUID
) -> ReviewerRecord:
    """Add an eligible user as an active reviewer.

    An existing row, including an inactive one, is a conflict. Reactivation
    is a separate operation. ``created_by`` is the acting reviewer.
    """

    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    user_id = _uuid(user_id, "user_id")
    try:
        with session.begin_nested():
            rows = _lock_reviewers(session)
            _require_active_member(rows, actor_user_id)
            _eligible_user(session, user_id)
            if any(row.user_id == user_id for row in rows):
                raise PolicyConflict("reviewer already exists")
            row = nc_leave_hr_reviewer(
                user_id=user_id,
                is_active=True,
                created_by=actor_user_id,
            )
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        raise PolicyConflict("reviewer already exists") from exc
    return _reviewer_record(row)


def deactivate_hr_reviewer(
    session: Session, *, actor_user_id: uuid.UUID, user_id: uuid.UUID
) -> ReviewerRecord:
    """Set an existing reviewer inactive.

    The last active reviewer stays active. The row is not deleted.
    """

    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    user_id = _uuid(user_id, "user_id")
    with session.begin_nested():
        rows = _lock_reviewers(session)
        _require_active_member(rows, actor_user_id)
        target = _reviewer_from(rows, user_id)
        if target.is_active is True and _active_count(rows) == 1:
            raise PolicyConflict("the last active reviewer cannot be deactivated")
        target.is_active = False
        session.flush()
    return _reviewer_record(target)


def reactivate_hr_reviewer(
    session: Session, *, actor_user_id: uuid.UUID, user_id: uuid.UUID
) -> ReviewerRecord:
    """Set an existing reviewer active again. ``created_by`` stays as stored."""

    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    user_id = _uuid(user_id, "user_id")
    with session.begin_nested():
        rows = _lock_reviewers(session)
        _require_active_member(rows, actor_user_id)
        target = _reviewer_from(rows, user_id)
        target.is_active = True
        session.flush()
    return _reviewer_record(target)


def get_current_policy(
    session: Session, *, actor_user_id: uuid.UUID
) -> PolicyRecord:
    """Return the one open policy version."""

    _lock_active_reviewer(session, actor_user_id)
    current = _current_policy(session, lock=False)
    if current is None:
        raise PolicyNotFound("open leave policy does not exist")
    return _policy_record(session, current)


def open_next_policy(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    effective_from: date,
    entitlements: dict[str, Decimal],
    saturday_is_weekend: bool,
    sunday_is_weekend: bool,
    retroactive_window_days: int | None = None,
    expiry_notice_lead_days: list | None = None,
    approval_reminder_after_days: int | None = None,
    outbox_max_attempts: int | None = None,
    outbox_backoff_seconds: int | None = None,
) -> PolicyRecord:
    """Open the next 1 January version and close the current one the day before.

    Operational columns stay null unless this call sets them. Posted
    balances and existing requests are not read or updated.
    """

    actor_user_id = _lock_active_reviewer(session, actor_user_id)
    start = _january_first(effective_from)
    amounts = _entitlements(entitlements)
    weekends = (
        _bool(saturday_is_weekend, "saturday_is_weekend"),
        _bool(sunday_is_weekend, "sunday_is_weekend"),
    )
    notice = _notice_days(expiry_notice_lead_days)
    intervals = (
        _optional_interval(approval_reminder_after_days, "approval_reminder_after_days"),
        _optional_interval(outbox_max_attempts, "outbox_max_attempts"),
        _optional_interval(outbox_backoff_seconds, "outbox_backoff_seconds"),
    )
    with session.begin_nested():
        current = _current_policy(session, lock=True)
        if current is None:
            raise PolicyNotFound("open leave policy does not exist")
        if current.effective_from.month != 1 or current.effective_from.day != 1:
            raise PolicyConflict("open policy does not start on 1 January")
        expected = date(current.effective_from.year + 1, 1, 1)
        if start != expected:
            raise PolicyConflict(
                "effective_from must be the next 1 January after the open policy"
            )
        window = (
            current.retroactive_window_days
            if retroactive_window_days is None
            else _window(retroactive_window_days)
        )
        _reject_overlap(session, current, start)
        current.effective_to = start - timedelta(days=1)
        session.flush()
        opened = nc_leave_policy(
            version_number=_next_version(session),
            effective_from=start,
            effective_to=None,
            leave_year_start_month=1,
            leave_year_start_day=1,
            saturday_is_weekend=weekends[0],
            sunday_is_weekend=weekends[1],
            retroactive_window_days=window,
            expiry_notice_lead_days=notice,
            approval_reminder_after_days=intervals[0],
            outbox_max_attempts=intervals[1],
            outbox_backoff_seconds=intervals[2],
            created_by=actor_user_id,
        )
        session.add(opened)
        session.flush()
        for current_type in _type_rows(session, current):
            session.add(
                nc_leave_type(
                    leave_policy_id=opened.leave_policy_id,
                    type_code=current_type.type_code,
                    display_name=current_type.display_name,
                    annual_entitlement=amounts[current_type.type_code],
                    credit_method=current_type.credit_method,
                    prorate_for_new_joiner=current_type.prorate_for_new_joiner,
                    credit_timing=current_type.credit_timing,
                    allow_carry_forward=current_type.allow_carry_forward,
                    carry_forward_cap=current_type.carry_forward_cap,
                    expires_at_leave_year_end=current_type.expires_at_leave_year_end,
                    is_paid=True,
                    sort_order=current_type.sort_order,
                )
            )
        session.flush()
    return _policy_record(session, opened)


def update_current_policy(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    changes: dict[str, object],
) -> PolicyRecord:
    """Patch only the four operational columns on the open policy.

    Entitlement, weekend flags, and the retroactive window are not patchable.
    A supplied interval must be greater than zero. Null clears that column.
    """

    _lock_active_reviewer(session, actor_user_id)
    if type(changes) is not dict:
        raise PolicyError("operational changes must be a dictionary")
    unknown = [name for name in changes if name not in _OPERATIONAL]
    if unknown:
        raise PolicyError(
            "operational patch cannot change " + ", ".join(sorted(unknown))
        )
    stored = {name: _operational_value(name, changes[name]) for name in changes}
    with session.begin_nested():
        current = _current_policy(session, lock=True)
        if current is None:
            raise PolicyNotFound("open leave policy does not exist")
        for name, value in stored.items():
            setattr(current, name, value)
        session.flush()
    return _policy_record(session, current)


def list_current_holidays(
    session: Session, *, actor_user_id: uuid.UUID, year: int
) -> tuple[HolidayRecord, ...]:
    """Return current holidays whose date falls in ``year``."""

    _lock_active_reviewer(session, actor_user_id)
    if type(year) is not int:
        raise PolicyError("year must be an integer")
    start = date(year, 1, 1)
    end = date(year, 12, 31)
    rows = session.scalars(
        select(nc_company_holiday)
        .where(
            nc_company_holiday.is_current.is_(True),
            nc_company_holiday.holiday_date >= start,
            nc_company_holiday.holiday_date <= end,
        )
        .order_by(nc_company_holiday.holiday_date, nc_company_holiday.holiday_id)
    ).all()
    return tuple(_holiday_record(row) for row in rows)


def add_holiday(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    holiday_date: date,
    holiday_name: str,
) -> HolidayRecord:
    """Insert one current holiday. A current row on that date is a conflict."""

    actor_user_id = _lock_active_reviewer(session, actor_user_id)
    holiday_date = _date(holiday_date, "holiday_date")
    holiday_name = _name(holiday_name)
    try:
        with session.begin_nested():
            if _current_on(session, holiday_date) is not None:
                raise PolicyConflict("a current holiday already uses that date")
            row = nc_company_holiday(
                holiday_date=holiday_date,
                holiday_name=holiday_name,
                is_current=True,
                created_by=actor_user_id,
            )
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        raise PolicyConflict("a current holiday already uses that date") from exc
    return _holiday_record(row)


def correct_holiday(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    holiday_id: uuid.UUID,
    holiday_date: date,
    holiday_name: str,
    correction_reason: str,
) -> HolidayRecord:
    """Insert a current replacement and mark the original row no longer current.

    The original date and name are not edited. A row that is already
    superseded cannot be corrected again.
    """

    actor_user_id = _lock_active_reviewer(session, actor_user_id)
    holiday_id = _uuid(holiday_id, "holiday_id")
    holiday_date = _date(holiday_date, "holiday_date")
    holiday_name = _name(holiday_name)
    reason = _reason(correction_reason)
    with session.begin_nested():
        original = _lock_holiday(session, holiday_id)
        if original is None:
            raise PolicyNotFound("holiday does not exist")
        if original.is_current is not True or original.superseded_at is not None:
            raise PolicyConflict("holiday is not current")
        if _replacement(session, original.holiday_id) is not None:
            raise PolicyConflict("holiday already has a correction")
        occupied = _current_on(session, holiday_date)
        if occupied is not None and occupied.holiday_id != original.holiday_id:
            raise PolicyConflict("a current holiday already uses that date")
        original.is_current = False
        original.superseded_at = datetime.now(timezone.utc)
        original.superseded_by = actor_user_id
        session.flush()
        replacement = nc_company_holiday(
            holiday_date=holiday_date,
            holiday_name=holiday_name,
            is_current=True,
            supersedes_holiday_id=original.holiday_id,
            correction_reason=reason,
            created_by=actor_user_id,
        )
        session.add(replacement)
        session.flush()
    return _holiday_record(replacement)


def set_joining_date(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    date_of_joining: date | None,
) -> EmploymentRecord:
    """Set one employee's joining date.

    An omitted call is not possible: the argument is required. ``None``
    clears only the joining date. The last working date and reporting
    manager stay as stored.
    """

    _lock_active_reviewer(session, actor_user_id)
    job_code = _uuid(job_code, "job_code")
    joining = _optional_date(date_of_joining, "date_of_joining")
    with session.begin_nested():
        employee = _lock_employee(session, job_code)
        _require_employment_order(joining, employee.last_working_date)
        employee.date_of_joining = joining
        session.flush()
    return _employment_record(employee)


def set_employment_dates(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    last_working_date: date | None | _Omitted = _OMITTED,
    reporting_manager_user_id: uuid.UUID | None | _Omitted = _OMITTED,
) -> EmploymentRecord:
    """Update the last working date, the reporting manager, or both.

    An argument left at its default is not written. ``None`` clears that
    field. A call that names neither field is refused and changes nothing.
    """

    _lock_active_reviewer(session, actor_user_id)
    job_code = _uuid(job_code, "job_code")
    if last_working_date is _OMITTED and reporting_manager_user_id is _OMITTED:
        raise PolicyError(
            "employment update must include last_working_date or "
            "reporting_manager_user_id"
        )
    if last_working_date is _OMITTED:
        last_working = _OMITTED
    else:
        last_working = _optional_date(last_working_date, "last_working_date")
    if reporting_manager_user_id is _OMITTED:
        manager_id: uuid.UUID | None | _Omitted = _OMITTED
    elif reporting_manager_user_id is None:
        manager_id = None
    else:
        manager_id = _uuid(reporting_manager_user_id, "reporting_manager_user_id")
        _eligible_user(session, manager_id)
    with session.begin_nested():
        employee = _lock_employee(session, job_code)
        stored_last = (
            employee.last_working_date if last_working is _OMITTED else last_working
        )
        _require_employment_order(employee.date_of_joining, stored_last)
        if last_working is not _OMITTED:
            employee.last_working_date = last_working
        if manager_id is not _OMITTED:
            employee.reporting_manager_user_id = manager_id
        session.flush()
    return _employment_record(employee)


def _lock_active_reviewer(session: Session, user_id: uuid.UUID) -> uuid.UUID:
    """Lock one membership row and accept only an active reviewer.

    Call this only when the operation will not then lock other reviewer
    rows. Membership changes use ``_lock_reviewers`` instead, so every
    transaction takes those rows in the same ``user_id`` order.
    """

    user_id = _uuid(user_id, "actor_user_id")
    statement = (
        select(nc_leave_hr_reviewer)
        .where(nc_leave_hr_reviewer.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    row = session.scalars(statement).one_or_none()
    if row is None or row.is_active is not True:
        raise PolicyForbidden("an active HR reviewer is required")
    return user_id


def _require_active_member(
    rows: list[nc_leave_hr_reviewer], actor_user_id: uuid.UUID
) -> None:
    """Accept the actor only from rows already locked in ``user_id`` order."""

    for row in rows:
        if row.user_id == actor_user_id and row.is_active is True:
            return
    raise PolicyForbidden("an active HR reviewer is required")


def _eligible_user(session: Session, user_id: uuid.UUID) -> None:
    user = session.get(nc_user, user_id)
    if user is None:
        raise PolicyNotFound("user does not exist")
    if user.deleted is not False:
        raise PolicyError("user is not eligible")


def _lock_reviewers(session: Session) -> list[nc_leave_hr_reviewer]:
    statement = (
        select(nc_leave_hr_reviewer)
        .order_by(nc_leave_hr_reviewer.user_id)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    return list(session.scalars(statement).all())


def _reviewer_from(
    rows: list[nc_leave_hr_reviewer], user_id: uuid.UUID
) -> nc_leave_hr_reviewer:
    for row in rows:
        if row.user_id == user_id:
            return row
    raise PolicyNotFound("reviewer does not exist")


def _active_count(rows: list[nc_leave_hr_reviewer]) -> int:
    return sum(row.is_active is True for row in rows)


def _current_policy(session: Session, *, lock: bool) -> nc_leave_policy | None:
    statement = (
        select(nc_leave_policy)
        .where(nc_leave_policy.effective_to.is_(None))
        .execution_options(populate_existing=True)
    )
    if lock and _postgresql(session):
        statement = statement.with_for_update()
    return session.scalars(statement).one_or_none()


def _reject_overlap(session: Session, current: nc_leave_policy, start: date) -> None:
    """Refuse a version whose range meets the new open-ended version.

    The current row is closed to the day before ``start`` by the caller, so
    it is not part of this check.
    """

    rows = session.scalars(select(nc_leave_policy)).all()
    for row in rows:
        if row.leave_policy_id == current.leave_policy_id:
            continue
        end = row.effective_to if row.effective_to is not None else date.max
        if row.effective_from <= end and start <= end:
            raise PolicyConflict("policy versions overlap")


def _next_version(session: Session) -> int:
    numbers = session.scalars(select(nc_leave_policy.version_number)).all()
    return max(numbers, default=0) + 1


def _type_rows(session: Session, policy: nc_leave_policy) -> list[nc_leave_type]:
    rows = list(
        session.scalars(
            select(nc_leave_type)
            .where(nc_leave_type.leave_policy_id == policy.leave_policy_id)
            .order_by(nc_leave_type.sort_order, nc_leave_type.type_code)
        ).all()
    )
    if {row.type_code for row in rows} != set(_TYPES) or len(rows) != len(_TYPES):
        raise PolicyError("the open policy does not have CL, SL, and EL")
    return rows


def _lock_holiday(session: Session, holiday_id: uuid.UUID) -> nc_company_holiday | None:
    statement = (
        select(nc_company_holiday)
        .where(nc_company_holiday.holiday_id == holiday_id)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    return session.scalars(statement).one_or_none()


def _current_on(session: Session, holiday_date: date) -> nc_company_holiday | None:
    return session.scalars(
        select(nc_company_holiday).where(
            nc_company_holiday.holiday_date == holiday_date,
            nc_company_holiday.is_current.is_(True),
        )
    ).one_or_none()


def _replacement(session: Session, holiday_id: uuid.UUID) -> nc_company_holiday | None:
    return session.scalars(
        select(nc_company_holiday).where(
            nc_company_holiday.supersedes_holiday_id == holiday_id
        )
    ).one_or_none()


def _policy_record(session: Session, policy: nc_leave_policy) -> PolicyRecord:
    session.refresh(policy)
    types = tuple(
        LeaveTypeRecord(
            leave_type_id=row.leave_type_id,
            type_code=row.type_code,
            annual_entitlement=row.annual_entitlement,
        )
        for row in _type_rows(session, policy)
    )
    return PolicyRecord(
        leave_policy_id=policy.leave_policy_id,
        version_number=policy.version_number,
        effective_from=policy.effective_from,
        effective_to=policy.effective_to,
        saturday_is_weekend=policy.saturday_is_weekend,
        sunday_is_weekend=policy.sunday_is_weekend,
        retroactive_window_days=policy.retroactive_window_days,
        expiry_notice_lead_days=policy.expiry_notice_lead_days,
        approval_reminder_after_days=policy.approval_reminder_after_days,
        outbox_max_attempts=policy.outbox_max_attempts,
        outbox_backoff_seconds=policy.outbox_backoff_seconds,
        types=types,
    )


def _reviewer_record(row: nc_leave_hr_reviewer) -> ReviewerRecord:
    return ReviewerRecord(
        user_id=row.user_id,
        is_active=row.is_active,
        created_by=row.created_by,
    )


def _holiday_record(row: nc_company_holiday) -> HolidayRecord:
    return HolidayRecord(
        holiday_id=row.holiday_id,
        holiday_date=row.holiday_date,
        holiday_name=row.holiday_name,
        is_current=row.is_current,
        supersedes_holiday_id=row.supersedes_holiday_id,
        correction_reason=row.correction_reason,
    )


def _entitlements(values: object) -> dict[str, Decimal]:
    if type(values) is not dict or set(values) != set(_TYPES):
        raise PolicyError("entitlements must contain CL, SL, and EL")
    stored: dict[str, Decimal] = {}
    for code in _TYPES:
        amount = values[code]
        if type(amount) is not Decimal or not amount.is_finite() or amount < _ZERO:
            raise PolicyError(f"{code} entitlement must be a non-negative Decimal")
        if amount != amount.quantize(_FOUR_PLACES):
            raise PolicyError(f"{code} entitlement must have four decimal places")
        stored[code] = amount.quantize(_FOUR_PLACES)
    return stored


def _operational_value(name: str, value: object) -> object:
    if name == "expiry_notice_lead_days":
        return _notice_days(value)
    return _optional_interval(value, name)


def _notice_days(value: object) -> list[int] | None:
    if value is None:
        return None
    if type(value) is not list:
        raise PolicyError("expiry_notice_lead_days must be a list of positive days or null")
    days: list[int] = []
    for item in value:
        if type(item) is bool or type(item) is not int or item <= 0:
            raise PolicyError("expiry_notice_lead_days must contain positive integers")
        if item in days:
            raise PolicyError("expiry_notice_lead_days must not contain duplicate days")
        days.append(item)
    return days


def _optional_interval(value: object, name: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise PolicyError(f"{name} must be greater than 0")
    return value


def _window(value: object) -> int:
    if type(value) is not int or value < 0:
        raise PolicyError("retroactive_window_days must be zero or greater")
    return value


def _january_first(value: object) -> date:
    day = _date(value, "effective_from")
    if day.month != 1 or day.day != 1:
        raise PolicyConflict("effective_from must be 1 January")
    return day


def _reason(value: object) -> str:
    if type(value) is not str or value.strip() == "" or len(value.strip()) > 500:
        raise PolicyError("correction_reason must be a non-blank string of at most 500 characters")
    return value.strip()


def _name(value: object) -> str:
    if type(value) is not str or value.strip() == "" or len(value.strip()) > 100:
        raise PolicyError("holiday_name must be a non-blank string of at most 100 characters")
    return value.strip()


def _bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise PolicyError(f"{name} must be a boolean")
    return value


def _lock_employee(session: Session, job_code: uuid.UUID) -> nc_EmployeeDetails:
    statement = (
        select(nc_EmployeeDetails)
        .where(nc_EmployeeDetails.job_code == job_code)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    employee = session.scalars(statement).one_or_none()
    if employee is None:
        raise EmployeeNotFound("employee does not exist")
    if employee.deleted is not False:
        raise PolicyError("employee is not active")
    return employee


def _employment_record(employee: nc_EmployeeDetails) -> EmploymentRecord:
    return EmploymentRecord(
        job_code=employee.job_code,
        date_of_joining=employee.date_of_joining,
        last_working_date=employee.last_working_date,
        reporting_manager_user_id=employee.reporting_manager_user_id,
    )


def _require_employment_order(joining: date | None, last_working: date | None) -> None:
    if joining is not None and last_working is not None and last_working < joining:
        raise PolicyError("last_working_date is before date_of_joining")


def _optional_date(value: object, name: str) -> date | None:
    if value is None:
        return None
    return _date(value, name)


def _date(value: object, name: str) -> date:
    if type(value) is not date:
        raise PolicyError(f"{name} must be a date")
    return value


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise PolicyError(f"{name} must be a UUID")
    return value


def _postgresql(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"
